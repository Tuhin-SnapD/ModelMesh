"""Routing strategy evaluation across eligible provider/model candidates."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal
from uuid import UUID

from modelmesh_api.orm import ModelCatalog, Provider
from modelmesh_api.resilience import CircuitSnapshot

RoutingStrategy = Literal["cost", "latency", "balanced", "priority"]
EndpointCapability = Literal["chat", "embeddings", "responses"]


def filter_by_endpoint_capability(
    items: list[tuple[ModelCatalog, Provider]],
    endpoint: EndpointCapability,
) -> list[tuple[ModelCatalog, Provider]]:
    """Filter candidate models by endpoint capability BEFORE provider ranking/dispatch."""
    compatible: list[tuple[ModelCatalog, Provider]] = []
    for model, provider in items:
        raw_endpoints = (model.capabilities or {}).get("endpoints")
        declared = (
            [str(e) for e in raw_endpoints]
            if isinstance(raw_endpoints, list) and len(raw_endpoints) > 0
            else None
        )
        if endpoint == "embeddings":
            if provider.provider_type not in ("openai", "ollama"):
                continue
            if declared is not None and "embeddings" not in declared:
                continue
        elif declared is not None and endpoint not in declared:
            continue
        compatible.append((model, provider))
    return compatible


@dataclass(frozen=True, slots=True)
class RankedCandidate:
    """Eligible model/provider candidate scored by the active routing strategy."""

    model: ModelCatalog
    provider: Provider
    blended_cost_per_1m_usd: Decimal
    ewma_latency_ms: float
    circuit_state: str
    score: float


def rank_candidates(
    items: list[tuple[ModelCatalog, Provider]],
    *,
    strategy: RoutingStrategy,
    circuit_snapshots: dict[UUID, CircuitSnapshot],
    latencies_ms: dict[UUID, float],
    weights_json: dict[str, float] | None = None,
) -> list[RankedCandidate]:
    """Filter circuit-open providers and rank candidates deterministically."""
    eligible: list[tuple[ModelCatalog, Provider, Decimal, float, CircuitSnapshot]] = []
    for model, provider in items:
        snap = circuit_snapshots.get(
            provider.id,
            CircuitSnapshot(state="CLOSED", failures=0, opened_until=0.0),
        )
        if snap.state == "OPEN":
            continue
        blended_cost = model.input_cost_per_1m_usd + model.output_cost_per_1m_usd
        lat = latencies_ms.get(model.id, 250.0)
        eligible.append((model, provider, blended_cost, lat, snap))

    if not eligible:
        return []

    if strategy == "cost":
        eligible.sort(key=lambda x: (x[2], x[3], x[1].priority, -x[0].weight))
        return [
            RankedCandidate(
                model=m,
                provider=p,
                blended_cost_per_1m_usd=cost,
                ewma_latency_ms=lat,
                circuit_state=snap.state,
                score=float(cost),
            )
            for m, p, cost, lat, snap in eligible
        ]

    if strategy == "latency":
        eligible.sort(key=lambda x: (x[3], x[2], x[1].priority, -x[0].weight))
        return [
            RankedCandidate(
                model=m,
                provider=p,
                blended_cost_per_1m_usd=cost,
                ewma_latency_ms=lat,
                circuit_state=snap.state,
                score=lat,
            )
            for m, p, cost, lat, snap in eligible
        ]

    if strategy == "priority":
        eligible.sort(key=lambda x: (x[1].priority, -x[0].weight, x[2], x[3]))
        return [
            RankedCandidate(
                model=m,
                provider=p,
                blended_cost_per_1m_usd=cost,
                ewma_latency_ms=lat,
                circuit_state=snap.state,
                score=float(p.priority),
            )
            for m, p, cost, lat, snap in eligible
        ]

    # Balanced strategy: normalized weighted combination of cost, latency, and recent failures.
    weights = weights_json or {}
    w_cost = float(weights.get("cost", 0.45))
    w_lat = float(weights.get("latency", 0.45))
    w_err = float(weights.get("error", 0.10))

    costs = [float(x[2]) for x in eligible]
    lats = [x[3] for x in eligible]
    min_c, max_c = min(costs), max(costs)
    min_l, max_l = min(lats), max(lats)
    span_c = max(max_c - min_c, 1e-9)
    span_l = max(max_l - min_l, 1e-9)

    scored: list[tuple[float, ModelCatalog, Provider, Decimal, float, CircuitSnapshot]] = []
    for m, p, cost, lat, snap in eligible:
        norm_c = 0.0 if max_c == min_c else (float(cost) - min_c) / span_c
        norm_l = 0.0 if max_l == min_l else (lat - min_l) / span_l
        err_penalty = min(1.0, snap.failures / 5.0)
        if snap.state == "HALF_OPEN":
            err_penalty = max(err_penalty, 0.5)
        total_score = (w_cost * norm_c) + (w_lat * norm_l) + (w_err * err_penalty)
        scored.append((total_score, m, p, cost, lat, snap))

    scored.sort(key=lambda x: (x[0], x[2].priority, -x[1].weight))
    return [
        RankedCandidate(
            model=m,
            provider=p,
            blended_cost_per_1m_usd=cost,
            ewma_latency_ms=lat,
            circuit_state=snap.state,
            score=round(score, 6),
        )
        for score, m, p, cost, lat, snap in scored
    ]
