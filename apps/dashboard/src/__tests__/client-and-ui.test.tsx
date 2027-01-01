import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import ControlPlaneApp from "@/components/ControlPlaneApp";
import { ApiRequestError, meshFetch } from "@/lib/client";

describe("meshFetch client helper", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("throws structured ApiRequestError on non-OK HTTP responses", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(
        JSON.stringify({
          error: {
            message: "Blocked by guardrail",
            code: "guardrail_violation",
            request_id: "req-err-1",
          },
        }),
        { status: 400, headers: { "content-type": "application/json" } },
      ),
    );

    await expect(
      meshFetch("v1/chat/completions", { method: "POST", token: "mm_live_abc", body: {} }),
    ).rejects.toMatchObject<Partial<ApiRequestError>>({
      status: 400,
      code: "guardrail_violation",
      requestId: "req-err-1",
    });
  });
});

describe("ControlPlaneApp M2 views and interactions", () => {
  afterEach(() => {
    window.sessionStorage.clear();
    vi.restoreAllMocks();
  });

  it("renders populated telemetry, switches to M2 Playground & Guardrails tabs, and sends cached/bypassed requests", async () => {
    window.sessionStorage.setItem("mm_admin_token", "mm_admin_test");
    window.sessionStorage.setItem("mm_inference_key", "mm_live_test");
    window.sessionStorage.setItem("mm_org_id", "org-1");

    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
      if (url === "/api/mesh/session") {
        return new Response(JSON.stringify({ adminConfigured: false, inferenceConfigured: false }), {
          status: 200,
        });
      }
      if (url.includes("health/ready")) {
        return new Response(
          JSON.stringify({
            status: "ok",
            checks: { postgres: { status: "ok", latency_ms: 2, error: null } },
          }),
          { status: 200 },
        );
      }
      if (url.endsWith("v1/admin/organizations")) {
        return new Response(
          JSON.stringify([
            {
              id: "org-1",
              name: "Acme AI",
              slug: "acme",
              status: "active",
              default_rpm: 600,
              default_tpm: 100000,
              created_at: "2027-01-01T00:00:00Z",
              updated_at: "2027-01-01T00:00:00Z",
            },
          ]),
          { status: 200 },
        );
      }
      if (url.includes("v1/admin/models")) {
        return new Response(
          JSON.stringify([
            {
              id: "mod-1",
              organization_id: "org-1",
              provider_id: "prov-1",
              public_model: "mesh-gpt",
              upstream_model: "gpt-4o-mini",
              capabilities: { endpoints: ["chat", "embeddings", "responses"] },
              input_cost_per_1m_usd: "0.15",
              output_cost_per_1m_usd: "0.60",
              weight: 100,
              is_enabled: true,
              created_at: "2027-01-01T00:00:00Z",
              updated_at: "2027-01-01T00:00:00Z",
            },
          ]),
          { status: 200 },
        );
      }
      if (url.includes("v1/admin/usage")) {
        return new Response(
          JSON.stringify([
            {
              id: "u-1",
              request_id: "req_abc12345",
              trace_id: null,
              organization_id: "org-1",
              team_id: null,
              api_key_id: "k-1",
              provider_id: null,
              model_id: null,
              requested_model: "mesh-gpt",
              upstream_model: "gpt-4o-mini",
              routing_strategy: "balanced",
              endpoint_type: "responses",
              is_streaming: false,
              cache_hit: true,
              guardrail_action: "redact",
              status: "succeeded",
              http_status: 200,
              prompt_tokens: 10,
              completion_tokens: 5,
              total_tokens: 15,
              cost_usd: "0",
              usage_estimated: false,
              latency_ms: 4,
              ttft_ms: null,
              failover_attempts: 0,
              error_code: null,
              created_at: "2027-01-01T00:00:00Z",
            },
          ]),
          { status: 200 },
        );
      }
      if (url.endsWith("/api/mesh/v1/embeddings")) {
        return new Response(
          JSON.stringify({
            object: "list",
            data: [{ object: "embedding", index: 0, embedding: [0.1, 0.2, 0.3] }],
            model: "mesh-gpt",
            usage: { prompt_tokens: 4, total_tokens: 4 },
          }),
          {
            status: 200,
            headers: {
              "content-type": "application/json",
              "x-modelmesh-provider": "cache",
              "x-modelmesh-cache-status": "HIT",
              "x-modelmesh-guardrail-action": "redact",
            },
          },
        );
      }
      return new Response(JSON.stringify([]), { status: 200 });
    });

    render(<ControlPlaneApp />);

    await waitFor(() => {
      expect(screen.getByText(/100\.0% cache hit/i)).toBeInTheDocument();
    });
    expect(screen.getByText("cache HIT")).toBeInTheDocument();
    expect(screen.getByText(/gr:redact/i)).toBeInTheDocument();

    // Switch to Guardrails & Webhooks tab
    fireEvent.click(screen.getByRole("button", { name: /Guardrails & Webhooks/i }));
    expect(screen.getByText(/Guardrail Policy \(Zero-Dependency Detectors\)/i)).toBeInTheDocument();
    expect(screen.getByText(/Register Signed Webhook Endpoint/i)).toBeInTheDocument();

    // Switch to Playground -> Embeddings mode -> execute with Bypass Cache checked
    fireEvent.click(screen.getByRole("button", { name: /Inference Playground/i }));
    fireEvent.click(screen.getByRole("button", { name: "/v1/embeddings" }));
    fireEvent.click(screen.getByLabelText(/Bypass Cache/i));
    fireEvent.click(screen.getByRole("button", { name: /Send Completion/i }));

    await waitFor(() => {
      expect(screen.getByText(/Embedding dimensions: 3/i)).toBeInTheDocument();
    });
    expect(screen.getByText("HIT")).toBeInTheDocument();
    expect(screen.getByText("redact")).toBeInTheDocument();

    const embCall = fetchMock.mock.calls.find(([u]) => u === "/api/mesh/v1/embeddings");
    expect(embCall).toBeDefined();
    expect((embCall?.[1]?.headers as Record<string, string>)["X-ModelMesh-Cache"]).toBe("bypass");
  });
});
