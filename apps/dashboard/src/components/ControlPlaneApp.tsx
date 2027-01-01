"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  Activity,
  AlertTriangle,
  Bell,
  CheckCircle2,
  Copy,
  Cpu,
  Database,
  DollarSign,
  KeyRound,
  Layers,
  Play,
  Plus,
  RefreshCw,
  RotateCw,
  Server,
  Shield,
  ShieldCheck,
  Sliders,
  Trash2,
  Users,
  Zap,
} from "lucide-react";
import { ApiRequestError, meshFetch } from "@/lib/client";
import type {
  ApiKeyItem,
  BudgetItem,
  GuardrailEventItem,
  GuardrailPolicyItem,
  HealthReadyResponse,
  ModelRoute,
  Organization,
  ProviderItem,
  RoutingPolicy,
  Team,
  UsageLedgerItem,
  WebhookDeliveryItem,
  WebhookEndpointItem,
} from "@/lib/types";

type TabId = "overview" | "playground" | "providers" | "routing" | "guardrails" | "keys";

function formatUsd(val: string | number): string {
  const num = typeof val === "string" ? parseFloat(val) : val;
  if (!Number.isFinite(num)) return "$0.0000";
  if (num === 0) return "$0.00";
  if (num < 0.01) return `$${num.toFixed(6)}`;
  return `$${num.toFixed(4)}`;
}

function formatCompact(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}K`;
  return String(n);
}

export default function ControlPlaneApp() {
  const [activeTab, setActiveTab] = useState<TabId>("overview");

  // Credentials (stored only in sessionStorage; never hardcoded)
  const [adminToken, setAdminToken] = useState<string>("");
  const [inferenceKey, setInferenceKey] = useState<string>("");
  const [serverSession, setServerSession] = useState<{
    adminConfigured: boolean;
    inferenceConfigured: boolean;
  }>({ adminConfigured: false, inferenceConfigured: false });
  const [showAuthModal, setShowAuthModal] = useState<boolean>(false);
  const [draftAdminToken, setDraftAdminToken] = useState<string>("");
  const [draftInferenceKey, setDraftInferenceKey] = useState<string>("");

  // Live infrastructure health
  const [health, setHealth] = useState<HealthReadyResponse | null>(null);
  const [healthError, setHealthError] = useState<string | null>(null);

  // Control plane state
  const [orgs, setOrgs] = useState<Organization[]>([]);
  const [selectedOrgId, setSelectedOrgId] = useState<string>("");
  const [teams, setTeams] = useState<Team[]>([]);
  const [providers, setProviders] = useState<ProviderItem[]>([]);
  const [models, setModels] = useState<ModelRoute[]>([]);
  const [policies, setPolicies] = useState<RoutingPolicy[]>([]);
  const [budgets, setBudgets] = useState<BudgetItem[]>([]);
  const [apiKeys, setApiKeys] = useState<ApiKeyItem[]>([]);
  const [usage, setUsage] = useState<UsageLedgerItem[]>([]);
  const [guardrails, setGuardrails] = useState<GuardrailPolicyItem[]>([]);
  const [guardrailEvents, setGuardrailEvents] = useState<GuardrailEventItem[]>([]);
  const [webhooks, setWebhooks] = useState<WebhookEndpointItem[]>([]);
  const [webhookDeliveries, setWebhookDeliveries] = useState<WebhookDeliveryItem[]>([]);

  const [loading, setLoading] = useState<boolean>(false);
  const [bannerError, setBannerError] = useState<string | null>(null);
  const [revealedKey, setRevealedKey] = useState<string | null>(null);
  const [revealedWebhookSecret, setRevealedWebhookSecret] = useState<string | null>(null);
  const [copiedId, setCopiedId] = useState<string | null>(null);

  // Forms
  const [newOrgName, setNewOrgName] = useState("");
  const [newOrgSlug, setNewOrgSlug] = useState("");
  const [newTeamName, setNewTeamName] = useState("");
  const [newTeamSlug, setNewTeamSlug] = useState("");

  const [provName, setProvName] = useState("");
  const [provType, setProvType] = useState<"openai" | "anthropic" | "ollama">("openai");
  const [provUrl, setProvUrl] = useState("https://api.openai.com");
  const [provKey, setProvKey] = useState("");
  const [provPriority, setProvPriority] = useState("10");

  const [modProvId, setModProvId] = useState("");
  const [modPublic, setModPublic] = useState("");
  const [modUpstream, setModUpstream] = useState("");
  const [modInCost, setModInCost] = useState("0.15");
  const [modOutCost, setModOutCost] = useState("0.60");

  const [polName, setPolName] = useState("default-balanced");
  const [polPattern, setPolPattern] = useState("*");
  const [polStrategy, setPolStrategy] = useState<"balanced" | "cost" | "latency" | "priority">(
    "balanced",
  );
  const [polFallback, setPolFallback] = useState(true);
  const [polMaxFailovers, setPolMaxFailovers] = useState("2");
  const [polCacheEnabled, setPolCacheEnabled] = useState(false);
  const [polCacheTtl, setPolCacheTtl] = useState("300");

  // Guardrails & Webhooks forms
  const [grName, setGrName] = useState("org-pii-protection");
  const [grMode, setGrMode] = useState<"audit" | "redact" | "block">("redact");
  const [grApplyOutput, setGrApplyOutput] = useState(false);
  const [grBlockedTerms, setGrBlockedTerms] = useState("");
  const [grPiiEmail, setGrPiiEmail] = useState(true);
  const [grPiiSsn, setGrPiiSsn] = useState(true);
  const [grPiiCard, setGrPiiCard] = useState(true);
  const [grSecretLeak, setGrSecretLeak] = useState(true);

  const [whName, setWhName] = useState("");
  const [whUrl, setWhUrl] = useState("https://hooks.example.com/modelmesh");
  const [whEvents, setWhEvents] = useState("budget.threshold_reached,budget.exhausted,circuit.opened,guardrail.blocked");

  const [budScope, setBudScope] = useState<"organization" | "team">("organization");
  const [budTeamId, setBudTeamId] = useState("");
  const [budPeriod, setBudPeriod] = useState<"monthly" | "daily">("monthly");
  const [budLimit, setBudLimit] = useState("25.00");

  const [keyName, setKeyName] = useState("");
  const [keyTeamId, setKeyTeamId] = useState("");
  const [keyScope, setKeyScope] = useState<"inference:execute" | "org:admin">("inference:execute");
  const [keyRpm, setKeyRpm] = useState("120");
  const [keyTpm, setKeyTpm] = useState("250000");

  // Playground state
  const [pgMode, setPgMode] = useState<"chat_completions" | "responses" | "embeddings">(
    "chat_completions",
  );
  const [pgModel, setPgModel] = useState("");
  const [pgStrategy, setPgStrategy] = useState<string>("");
  const [pgStream, setPgStream] = useState<boolean>(true);
  const [pgCacheBypass, setPgCacheBypass] = useState<boolean>(false);
  const [pgSystem, setPgSystem] = useState("You are a concise production assistant.");
  const [pgPrompt, setPgPrompt] = useState("Summarize why multi-provider failover matters in 2 sentences.");
  const [pgOutput, setPgOutput] = useState<string>("");
  const [pgRunning, setPgRunning] = useState<boolean>(false);
  const [pgMeta, setPgMeta] = useState<{
    provider?: string;
    requestId?: string;
    cacheStatus?: string;
    guardrailAction?: string;
    remReq?: string;
    remTok?: string;
    status?: number;
    latencyMs?: number;
    usage?: { prompt_tokens: number; completion_tokens: number; total_tokens: number };
  } | null>(null);

  const [usageFilter, setUsageFilter] = useState<string>("all");

  // Hydrate credentials from sessionStorage or server-side dev proxy session
  useEffect(() => {
    const savedAdmin = window.sessionStorage.getItem("mm_admin_token") || "";
    const savedInf = window.sessionStorage.getItem("mm_inference_key") || "";
    const savedOrg = window.sessionStorage.getItem("mm_org_id") || "";
    if (savedAdmin) {
      setAdminToken(savedAdmin);
      setDraftAdminToken(savedAdmin);
    }
    if (savedInf) {
      setInferenceKey(savedInf);
      setDraftInferenceKey(savedInf);
    }
    if (savedOrg) setSelectedOrgId(savedOrg);

    fetch("/api/mesh/session", { cache: "no-store" })
      .then((r) => (r.ok ? r.json() : null))
      .then((data: { adminConfigured?: boolean; inferenceConfigured?: boolean } | null) => {
        if (data) {
          setServerSession({
            adminConfigured: Boolean(data.adminConfigured),
            inferenceConfigured: Boolean(data.inferenceConfigured),
          });
        }
      })
      .catch(() => undefined);
  }, []);

  const refreshHealth = useCallback(async () => {
    try {
      const h = await meshFetch<HealthReadyResponse>("health/ready");
      setHealth(h);
      setHealthError(null);
    } catch (err) {
      setHealthError(err instanceof Error ? err.message : "Health check failed");
    }
  }, []);

  const hasAdminAuth = Boolean(adminToken || serverSession.adminConfigured);
  const hasInferenceAuth = Boolean(inferenceKey || serverSession.inferenceConfigured);

  const refreshControlPlane = useCallback(
    async (tok: string, orgOverride?: string) => {
      if (!tok && !serverSession.adminConfigured) return;
      setLoading(true);
      setBannerError(null);
      try {
        let orgList: Organization[] = [];
        try {
          orgList = await meshFetch<Organization[]>("v1/admin/organizations", { token: tok });
          setOrgs(orgList);
        } catch (err) {
          // Non-bootstrap org:admin keys may not list all orgs; proceed without org list
          if (!(err instanceof ApiRequestError && err.status === 403)) {
            throw err;
          }
        }

        const activeOrg =
          orgOverride ||
          (selectedOrgId && orgList.some((o) => o.id === selectedOrgId)
            ? selectedOrgId
            : orgList[0]?.id || "");

        if (activeOrg && activeOrg !== selectedOrgId) {
          setSelectedOrgId(activeOrg);
          window.sessionStorage.setItem("mm_org_id", activeOrg);
        }

        const q = activeOrg ? `?organization_id=${encodeURIComponent(activeOrg)}` : "";

        const [pList, mList, polList, bList, kList, uList, tList, grList, grEvList, whList, whDelList] =
          await Promise.all([
            meshFetch<ProviderItem[]>(`v1/admin/providers${q}`, { token: tok }),
            meshFetch<ModelRoute[]>(`v1/admin/models${q}`, { token: tok }),
            meshFetch<RoutingPolicy[]>(`v1/admin/routing-policies${q}`, { token: tok }),
            meshFetch<BudgetItem[]>(`v1/admin/budgets${q}`, { token: tok }),
            meshFetch<ApiKeyItem[]>(`v1/admin/api-keys${q}`, { token: tok }),
            meshFetch<UsageLedgerItem[]>(
              `v1/admin/usage${q}${q ? "&" : "?"}limit=50`,
              { token: tok },
            ),
            activeOrg
              ? meshFetch<Team[]>(`v1/admin/organizations/${activeOrg}/teams`, { token: tok })
              : Promise.resolve([] as Team[]),
            activeOrg
              ? meshFetch<GuardrailPolicyItem[]>(
                  `v1/admin/organizations/${activeOrg}/guardrails`,
                  { token: tok },
                )
              : Promise.resolve([] as GuardrailPolicyItem[]),
            activeOrg
              ? meshFetch<GuardrailEventItem[]>(
                  `v1/admin/organizations/${activeOrg}/guardrail-events?limit=25`,
                  { token: tok },
                )
              : Promise.resolve([] as GuardrailEventItem[]),
            activeOrg
              ? meshFetch<WebhookEndpointItem[]>(
                  `v1/admin/organizations/${activeOrg}/webhooks`,
                  { token: tok },
                )
              : Promise.resolve([] as WebhookEndpointItem[]),
            activeOrg
              ? meshFetch<WebhookDeliveryItem[]>(
                  `v1/admin/organizations/${activeOrg}/webhook-deliveries?limit=25`,
                  { token: tok },
                )
              : Promise.resolve([] as WebhookDeliveryItem[]),
          ]);

        setProviders(pList);
        setModels(mList);
        setPolicies(polList);
        setBudgets(bList);
        setApiKeys(kList);
        setUsage(uList);
        setTeams(tList);
        setGuardrails(grList);
        setGuardrailEvents(grEvList);
        setWebhooks(whList);
        setWebhookDeliveries(whDelList);

        if (!modProvId && pList[0]) setModProvId(pList[0].id);
        if (!pgModel && mList[0]) setPgModel(mList[0].public_model);
      } catch (err) {
        setBannerError(err instanceof Error ? err.message : "Failed to load control plane data");
      } finally {
        setLoading(false);
      }
    },
    [modProvId, pgModel, selectedOrgId, serverSession.adminConfigured],
  );

  useEffect(() => {
    refreshHealth();
    const id = window.setInterval(refreshHealth, 15000);
    return () => window.clearInterval(id);
  }, [refreshHealth]);

  useEffect(() => {
    if (hasAdminAuth) {
      refreshControlPlane(adminToken);
    }
  }, [adminToken, hasAdminAuth, selectedOrgId, refreshControlPlane]);

  const handleSaveCredentials = (e: React.FormEvent) => {
    e.preventDefault();
    const cleanAdmin = draftAdminToken.trim();
    const cleanInf = draftInferenceKey.trim();
    window.sessionStorage.setItem("mm_admin_token", cleanAdmin);
    window.sessionStorage.setItem("mm_inference_key", cleanInf);
    setAdminToken(cleanAdmin);
    setInferenceKey(cleanInf);
    setShowAuthModal(false);
  };

  const copyText = async (text: string, id: string) => {
    await navigator.clipboard.writeText(text);
    setCopiedId(id);
    window.setTimeout(() => setCopiedId(null), 1500);
  };

  const kpis = useMemo(() => {
    const total = usage.length;
    const succeeded = usage.filter((u) => u.status === "succeeded").length;
    const failovers = usage.reduce((acc, u) => acc + u.failover_attempts, 0);
    const tokens = usage.reduce((acc, u) => acc + u.total_tokens, 0);
    const totalCost = usage.reduce((acc, u) => acc + parseFloat(u.cost_usd || "0"), 0);
    const avgLatency =
      total > 0 ? Math.round(usage.reduce((acc, u) => acc + u.latency_ms, 0) / total) : 0;
    const successRate = total > 0 ? ((succeeded / total) * 100).toFixed(1) : "100.0";
    const cacheHits = usage.filter((u) => u.cache_hit).length;
    const cacheHitRate = total > 0 ? ((cacheHits / total) * 100).toFixed(1) : "0.0";
    const guardrailHits = usage.filter((u) => u.guardrail_action && u.guardrail_action !== "none").length;
    return {
      total,
      succeeded,
      failovers,
      tokens,
      totalCost,
      avgLatency,
      successRate,
      cacheHits,
      cacheHitRate,
      guardrailHits,
    };
  }, [usage]);

  const filteredUsage = useMemo(() => {
    if (usageFilter === "all") return usage;
    return usage.filter((u) => u.status === usageFilter);
  }, [usage, usageFilter]);

  const providerNameById = useMemo(() => {
    const map: Record<string, ProviderItem> = {};
    for (const p of providers) map[p.id] = p;
    return map;
  }, [providers]);

  const teamNameById = useMemo(() => {
    const map: Record<string, string> = {};
    for (const t of teams) map[t.id] = t.name;
    return map;
  }, [teams]);

  const uniqueModelAliases = useMemo(() => {
    return Array.from(new Set(models.filter((m) => m.is_enabled).map((m) => m.public_model)));
  }, [models]);

  // Actions
  const handleCreateOrg = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      const created = await meshFetch<Organization>("v1/admin/organizations", {
        method: "POST",
        token: adminToken,
        body: { name: newOrgName.trim(), slug: newOrgSlug.trim() },
      });
      setNewOrgName("");
      setNewOrgSlug("");
      setSelectedOrgId(created.id);
      window.sessionStorage.setItem("mm_org_id", created.id);
      await refreshControlPlane(adminToken, created.id);
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Create organization failed");
    }
  };

  const handleCreateTeam = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedOrgId) return;
    try {
      await meshFetch<Team>(`v1/admin/organizations/${selectedOrgId}/teams`, {
        method: "POST",
        token: adminToken,
        body: { name: newTeamName.trim(), slug: newTeamSlug.trim() },
      });
      setNewTeamName("");
      setNewTeamSlug("");
      await refreshControlPlane(adminToken);
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Create team failed");
    }
  };

  const handleCreateProvider = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      await meshFetch<ProviderItem>("v1/admin/providers", {
        method: "POST",
        token: adminToken,
        body: {
          organization_id: selectedOrgId || undefined,
          name: provName.trim(),
          provider_type: provType,
          base_url: provUrl.trim(),
          api_key: provKey.trim() || undefined,
          priority: parseInt(provPriority, 10) || 100,
        },
      });
      setProvName("");
      setProvKey("");
      await refreshControlPlane(adminToken);
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Register provider failed");
    }
  };

  const handleToggleProviderStatus = async (p: ProviderItem) => {
    try {
      const q = selectedOrgId ? `?organization_id=${encodeURIComponent(selectedOrgId)}` : "";
      await meshFetch<ProviderItem>(`v1/admin/providers/${p.id}${q}`, {
        method: "PATCH",
        token: adminToken,
        body: { status: p.status === "active" ? "disabled" : "active" },
      });
      await refreshControlPlane(adminToken);
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Update provider failed");
    }
  };

  const handleCreateModel = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      await meshFetch<ModelRoute>("v1/admin/models", {
        method: "POST",
        token: adminToken,
        body: {
          organization_id: selectedOrgId || undefined,
          provider_id: modProvId,
          public_model: modPublic.trim(),
          upstream_model: modUpstream.trim(),
          input_cost_per_1m_usd: modInCost.trim(),
          output_cost_per_1m_usd: modOutCost.trim(),
        },
      });
      setModPublic("");
      setModUpstream("");
      await refreshControlPlane(adminToken);
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Create model failed");
    }
  };

  const handleUpsertPolicy = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      await meshFetch<RoutingPolicy>("v1/admin/routing-policies", {
        method: "POST",
        token: adminToken,
        body: {
          organization_id: selectedOrgId || undefined,
          name: polName.trim(),
          model_pattern: polPattern.trim(),
          strategy: polStrategy,
          fallback_enabled: polFallback,
          max_failover_attempts: parseInt(polMaxFailovers, 10) || 0,
          cache_enabled: polCacheEnabled,
          cache_ttl_seconds: parseInt(polCacheTtl, 10) || 300,
        },
      });
      await refreshControlPlane(adminToken);
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Save routing policy failed");
    }
  };

  const handleCreateGuardrail = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedOrgId) return;
    try {
      const blockedTerms = grBlockedTerms
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      await meshFetch<GuardrailPolicyItem>(
        `v1/admin/organizations/${selectedOrgId}/guardrails`,
        {
          method: "POST",
          token: adminToken,
          body: {
            name: grName.trim(),
            mode: grMode,
            apply_to_output: grApplyOutput,
            rules_json: {
              pii_email: grPiiEmail,
              pii_ssn: grPiiSsn,
              pii_credit_card: grPiiCard,
              secret_leak: grSecretLeak,
              blocked_terms: blockedTerms,
            },
          },
        },
      );
      await refreshControlPlane(adminToken);
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Create guardrail policy failed");
    }
  };

  const handleDeleteGuardrail = async (policyId: string) => {
    if (!selectedOrgId) return;
    try {
      await meshFetch<void>(
        `v1/admin/organizations/${selectedOrgId}/guardrails/${policyId}`,
        { method: "DELETE", token: adminToken },
      );
      await refreshControlPlane(adminToken);
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Delete guardrail failed");
    }
  };

  const handleCreateWebhook = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedOrgId) return;
    try {
      const events = whEvents
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      const created = await meshFetch<WebhookEndpointItem>(
        `v1/admin/organizations/${selectedOrgId}/webhooks`,
        {
          method: "POST",
          token: adminToken,
          body: {
            name: whName.trim(),
            url: whUrl.trim(),
            subscribed_events: events,
          },
        },
      );
      setWhName("");
      if (created.signing_secret) {
        setRevealedWebhookSecret(created.signing_secret);
      }
      await refreshControlPlane(adminToken);
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Create webhook failed");
    }
  };

  const handleDeleteWebhook = async (webhookId: string) => {
    if (!selectedOrgId) return;
    try {
      await meshFetch<void>(
        `v1/admin/organizations/${selectedOrgId}/webhooks/${webhookId}`,
        { method: "DELETE", token: adminToken },
      );
      await refreshControlPlane(adminToken);
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Delete webhook failed");
    }
  };

  const handleTestWebhook = async (webhookId: string) => {
    if (!selectedOrgId) return;
    try {
      await meshFetch(
        `v1/admin/organizations/${selectedOrgId}/webhooks/${webhookId}/test`,
        { method: "POST", token: adminToken },
      );
      await refreshControlPlane(adminToken);
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Trigger webhook test failed");
    }
  };

  const handleCreateBudget = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      await meshFetch<BudgetItem>("v1/admin/budgets", {
        method: "POST",
        token: adminToken,
        body: {
          organization_id: selectedOrgId || undefined,
          team_id: budScope === "team" ? budTeamId || null : null,
          scope_type: budScope,
          period: budPeriod,
          limit_usd: budLimit.trim(),
          hard_limit: true,
        },
      });
      await refreshControlPlane(adminToken);
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Create budget failed");
    }
  };

  const handleCreateKey = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      const created = await meshFetch<ApiKeyItem>("v1/admin/api-keys", {
        method: "POST",
        token: adminToken,
        body: {
          organization_id: selectedOrgId || undefined,
          team_id: keyTeamId || null,
          name: keyName.trim(),
          scopes: [keyScope],
          rate_limit_rpm: parseInt(keyRpm, 10) || 600,
          rate_limit_tpm: parseInt(keyTpm, 10) || 1000000,
        },
      });
      setKeyName("");
      if (created.api_key) {
        setRevealedKey(created.api_key);
        if (keyScope === "inference:execute") {
          setInferenceKey(created.api_key);
          setDraftInferenceKey(created.api_key);
          window.sessionStorage.setItem("mm_inference_key", created.api_key);
        }
      }
      await refreshControlPlane(adminToken);
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Issue API key failed");
    }
  };

  const handleRevokeKey = async (keyId: string) => {
    try {
      const q = selectedOrgId ? `?organization_id=${encodeURIComponent(selectedOrgId)}` : "";
      await meshFetch<ApiKeyItem>(`v1/admin/api-keys/${keyId}/revoke${q}`, {
        method: "POST",
        token: adminToken,
      });
      await refreshControlPlane(adminToken);
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Revoke API key failed");
    }
  };

  const handleRotateKey = async (keyId: string) => {
    try {
      const q = selectedOrgId ? `?organization_id=${encodeURIComponent(selectedOrgId)}` : "";
      const rotated = await meshFetch<ApiKeyItem>(`v1/admin/api-keys/${keyId}/rotate${q}`, {
        method: "POST",
        token: adminToken,
      });
      if (rotated.api_key) {
        setRevealedKey(rotated.api_key);
      }
      await refreshControlPlane(adminToken);
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Rotate API key failed");
    }
  };

  const handleRunPlayground = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!hasInferenceAuth) {
      setShowAuthModal(true);
      return;
    }
    setPgRunning(true);
    setPgOutput("");
    setPgMeta(null);
    const t0 = performance.now();

    try {
      const headers: Record<string, string> = {
        "Content-Type": "application/json",
      };
      if (inferenceKey) {
        headers["Authorization"] = `Bearer ${inferenceKey}`;
      }
      if (pgStrategy) {
        headers["X-ModelMesh-Routing-Strategy"] = pgStrategy;
      }
      if (pgCacheBypass) {
        headers["X-ModelMesh-Cache"] = "bypass";
      }

      const useStream = pgMode !== "embeddings" && pgStream;
      let endpoint = "/api/mesh/v1/chat/completions";
      let reqBody: Record<string, unknown>;

      if (pgMode === "embeddings") {
        endpoint = "/api/mesh/v1/embeddings";
        reqBody = {
          model: pgModel,
          input: pgPrompt.trim(),
        };
      } else if (pgMode === "responses") {
        endpoint = "/api/mesh/v1/responses";
        reqBody = {
          model: pgModel,
          input: pgPrompt.trim(),
          ...(pgSystem.trim() ? { instructions: pgSystem.trim() } : {}),
          stream: useStream,
        };
      } else {
        const messages = [
          ...(pgSystem.trim() ? [{ role: "system", content: pgSystem.trim() }] : []),
          { role: "user", content: pgPrompt.trim() },
        ];
        reqBody = {
          model: pgModel,
          messages,
          stream: useStream,
          ...(useStream ? { stream_options: { include_usage: true } } : {}),
        };
      }

      const res = await fetch(endpoint, {
        method: "POST",
        headers,
        body: JSON.stringify(reqBody),
      });

      const metaBase = {
        provider: res.headers.get("x-modelmesh-provider") || undefined,
        requestId: res.headers.get("x-request-id") || undefined,
        cacheStatus: res.headers.get("x-modelmesh-cache-status") || undefined,
        guardrailAction: res.headers.get("x-modelmesh-guardrail-action") || undefined,
        remReq: res.headers.get("x-ratelimit-remaining-requests") || undefined,
        remTok: res.headers.get("x-ratelimit-remaining-tokens") || undefined,
        status: res.status,
      };

      if (!res.ok) {
        const errBody = await res.json().catch(() => ({}));
        setPgMeta({ ...metaBase, latencyMs: Math.round(performance.now() - t0) });
        setPgOutput(JSON.stringify(errBody, null, 2));
        return;
      }

      if (!useStream) {
        const json = await res.json();
        const rawUsage = json.usage || {};
        const normUsage =
          rawUsage.prompt_tokens !== undefined || rawUsage.input_tokens !== undefined
            ? {
                prompt_tokens: rawUsage.prompt_tokens ?? rawUsage.input_tokens ?? 0,
                completion_tokens: rawUsage.completion_tokens ?? rawUsage.output_tokens ?? 0,
                total_tokens: rawUsage.total_tokens ?? 0,
              }
            : undefined;
        setPgMeta({
          ...metaBase,
          latencyMs: Math.round(performance.now() - t0),
          usage: normUsage,
        });
        if (pgMode === "embeddings") {
          const vec = json.data?.[0]?.embedding || [];
          setPgOutput(
            `Embedding dimensions: ${Array.isArray(vec) ? vec.length : "base64"}\nSample vector: ${JSON.stringify(Array.isArray(vec) ? vec.slice(0, 8) : vec)}`,
          );
        } else if (pgMode === "responses") {
          setPgOutput(json.output?.[0]?.content?.[0]?.text || "");
        } else {
          setPgOutput(json.choices?.[0]?.message?.content || "");
        }
      } else {
        setPgMeta(metaBase);
        const reader = res.body?.getReader();
        const decoder = new TextDecoder();
        let buffer = "";
        let acc = "";
        let finalUsage:
          | { prompt_tokens: number; completion_tokens: number; total_tokens: number }
          | undefined;

        if (reader) {
          while (true) {
            const { done, value } = await reader.read();
            if (done) break;
            buffer += decoder.decode(value, { stream: true });
            const parts = buffer.split("\n\n");
            buffer = parts.pop() || "";
            for (const part of parts) {
              const lines = part.split("\n");
              for (const line of lines) {
                if (!line.startsWith("data:")) continue;
                const payload = line.slice(5).trim();
                if (payload === "[DONE]") continue;
                try {
                  const parsed = JSON.parse(payload);
                  const delta =
                    parsed.choices?.[0]?.delta?.content ??
                    (parsed.type === "response.output_text.delta" ? parsed.delta : undefined);
                  if (delta) {
                    acc += delta;
                    setPgOutput(acc);
                  }
                  if (parsed.usage) {
                    finalUsage = parsed.usage;
                  } else if (parsed.type === "response.completed" && parsed.response?.usage) {
                    const u = parsed.response.usage;
                    finalUsage = {
                      prompt_tokens: u.input_tokens ?? 0,
                      completion_tokens: u.output_tokens ?? 0,
                      total_tokens: u.total_tokens ?? 0,
                    };
                  }
                } catch {
                  // ignore partial JSON frames
                }
              }
            }
          }
        }
        setPgMeta({
          ...metaBase,
          latencyMs: Math.round(performance.now() - t0),
          usage: finalUsage,
        });
      }

      if (hasAdminAuth) {
        await refreshControlPlane(adminToken);
      }
    } catch (err) {
      setPgOutput(err instanceof Error ? err.message : "Inference call failed");
    } finally {
      setPgRunning(false);
    }
  };

  const navItems: { id: TabId; label: string; icon: React.ReactNode }[] = [
    { id: "overview", label: "Overview & Ledger", icon: <Activity className="h-4 w-4" /> },
    { id: "playground", label: "Inference Playground", icon: <Play className="h-4 w-4" /> },
    { id: "providers", label: "Providers & Models", icon: <Server className="h-4 w-4" /> },
    { id: "routing", label: "Routing & Budgets", icon: <Sliders className="h-4 w-4" /> },
    { id: "guardrails", label: "Guardrails & Webhooks", icon: <Shield className="h-4 w-4" /> },
    { id: "keys", label: "Teams & API Keys", icon: <KeyRound className="h-4 w-4" /> },
  ];

  return (
    <div className="min-h-screen bg-zinc-950 text-zinc-100 flex flex-col">
      {/* Top Header */}
      <header className="border-b border-zinc-800/80 bg-zinc-950/90 backdrop-blur sticky top-0 z-30">
        <div className="max-w-[1440px] mx-auto px-5 h-14 flex items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <div className="h-8 w-8 rounded-lg bg-emerald-500/15 border border-emerald-500/40 flex items-center justify-center text-emerald-400">
              <Layers className="h-4 w-4" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <span className="font-semibold tracking-tight text-zinc-100">ModelMesh</span>
                <span className="text-[11px] font-mono px-1.5 py-0.5 rounded bg-emerald-500/10 text-emerald-400 border border-emerald-500/20">
                  Control Plane
                </span>
              </div>
            </div>
          </div>

          {/* Live Infra Health Strip */}
          <div className="hidden lg:flex items-center gap-2 bg-zinc-900/70 border border-zinc-800 rounded-full px-3 py-1">
            <span className="text-[11px] uppercase tracking-wider text-zinc-400 mr-1">
              Data Plane
            </span>
            {health ? (
              Object.entries(health.checks).map(([name, check]) => (
                <span
                  key={name}
                  className="inline-flex items-center gap-1.5 text-xs font-mono px-2 py-0.5 rounded-full bg-zinc-950 border border-zinc-800"
                >
                  <span
                    className={`h-1.5 w-1.5 rounded-full ${
                      check.status === "ok" ? "bg-emerald-400" : "bg-rose-400"
                    }`}
                  />
                  <span className="text-zinc-300">{name}</span>
                  <span className="text-zinc-500">{check.latency_ms}ms</span>
                </span>
              ))
            ) : (
              <span className="text-xs text-amber-400 font-mono">
                {healthError ? "API unreachable" : "probing..."}
              </span>
            )}
          </div>

          <div className="flex items-center gap-2.5">
            {orgs.length > 0 && (
              <select
                value={selectedOrgId}
                onChange={(e) => {
                  setSelectedOrgId(e.target.value);
                  window.sessionStorage.setItem("mm_org_id", e.target.value);
                }}
                className="bg-zinc-900 border border-zinc-800 rounded-md px-2.5 py-1.5 text-xs text-zinc-200 focus:outline-none focus:border-emerald-500"
              >
                {orgs.map((o) => (
                  <option key={o.id} value={o.id}>
                    {o.name} ({o.slug})
                  </option>
                ))}
              </select>
            )}

            <button
              type="button"
              onClick={() => {
                refreshHealth();
                if (hasAdminAuth) refreshControlPlane(adminToken);
              }}
              className="inline-flex items-center gap-1.5 rounded-md border border-zinc-800 bg-zinc-900 px-2.5 py-1.5 text-xs font-medium text-zinc-300 hover:bg-zinc-800 hover:text-white transition"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
              Sync
            </button>

            <button
              type="button"
              onClick={() => {
                setDraftAdminToken(adminToken);
                setDraftInferenceKey(inferenceKey);
                setShowAuthModal(true);
              }}
              className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium border transition ${
                hasAdminAuth
                  ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300 hover:bg-emerald-500/20"
                  : "border-amber-500/40 bg-amber-500/10 text-amber-300 hover:bg-amber-500/20"
              }`}
            >
              <ShieldCheck className="h-3.5 w-3.5" />
              {hasAdminAuth ? "Connected" : "Connect Credentials"}
            </button>
          </div>
        </div>
      </header>

      {/* Main Layout */}
      <div className="flex-1 max-w-[1440px] w-full mx-auto flex flex-col md:flex-row">
        {/* Sidebar */}
        <aside className="w-full md:w-56 shrink-0 border-b md:border-b-0 md:border-r border-zinc-800/80 p-3 flex md:flex-col gap-1 overflow-x-auto">
          {navItems.map((item) => {
            const active = activeTab === item.id;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => setActiveTab(item.id)}
                className={`flex items-center gap-2.5 px-3 py-2 rounded-md text-xs font-medium whitespace-nowrap transition ${
                  active
                    ? "bg-zinc-800/90 text-white border border-zinc-700/70"
                    : "text-zinc-400 hover:text-zinc-200 hover:bg-zinc-900/60 border border-transparent"
                }`}
              >
                {item.icon}
                {item.label}
              </button>
            );
          })}

          <div className="hidden md:block mt-auto pt-4 border-t border-zinc-800/70 px-2 space-y-2 text-[11px] text-zinc-500">
            <div className="flex items-center justify-between">
              <span>Gateway API</span>
              <span className="font-mono text-zinc-300">/v1/chat/completions</span>
            </div>
            <div className="flex items-center justify-between">
              <span>Secret Vault</span>
              <span className="font-mono text-emerald-400">AES-256-GCM</span>
            </div>
            <div className="flex items-center justify-between">
              <span>Ledger Precision</span>
              <span className="font-mono text-zinc-300">NUMERIC(18,8)</span>
            </div>
          </div>
        </aside>

        {/* Content Area */}
        <main className="flex-1 p-5 md:p-6 space-y-6 overflow-x-hidden">
          {bannerError && (
            <div className="flex items-center justify-between gap-3 rounded-lg border border-rose-500/30 bg-rose-500/10 px-4 py-2.5 text-xs text-rose-200">
              <div className="flex items-center gap-2">
                <AlertTriangle className="h-4 w-4 text-rose-400 shrink-0" />
                <span>{bannerError}</span>
              </div>
              <button
                type="button"
                onClick={() => setBannerError(null)}
                className="text-rose-300 hover:text-white"
              >
                Dismiss
              </button>
            </div>
          )}

          {revealedKey && (
            <div className="flex items-center justify-between gap-3 rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-4 py-3 text-xs">
              <div className="space-y-1">
                <div className="font-medium text-emerald-300">
                  API Key Issued — Copy now; plaintext is never stored or displayed again
                </div>
                <div className="font-mono text-zinc-100 break-all">{revealedKey}</div>
              </div>
              <div className="flex items-center gap-2 shrink-0">
                <button
                  type="button"
                  onClick={() => copyText(revealedKey, "revealed")}
                  className="inline-flex items-center gap-1 rounded bg-emerald-600 hover:bg-emerald-500 px-2.5 py-1.5 text-white font-medium"
                >
                  <Copy className="h-3.5 w-3.5" />
                  {copiedId === "revealed" ? "Copied" : "Copy"}
                </button>
                <button
                  type="button"
                  onClick={() => setRevealedKey(null)}
                  className="text-zinc-400 hover:text-white px-2"
                >
                  Close
                </button>
              </div>
            </div>
          )}

          {!hasAdminAuth && (
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/50 p-6 flex flex-col sm:flex-row items-start sm:items-center justify-between gap-4">
              <div className="space-y-1">
                <h2 className="text-sm font-semibold text-white">
                  Connect to your ModelMesh Control Plane
                </h2>
                <p className="text-xs text-zinc-400 max-w-2xl">
                  Authenticate with your Bootstrap Admin Token or organization{" "}
                  <code className="text-zinc-200">org:admin</code> API key to manage tenants,
                  encrypted providers, routing policies, USD budgets, and live inference traffic.
                </p>
              </div>
              <button
                type="button"
                onClick={() => setShowAuthModal(true)}
                className="inline-flex items-center gap-2 rounded-md bg-emerald-500 hover:bg-emerald-400 text-zinc-950 font-semibold text-xs px-4 py-2 shrink-0 transition"
              >
                <KeyRound className="h-3.5 w-3.5" />
                Enter Credentials
              </button>
            </div>
          )}

          {/* TAB 1: OVERVIEW & LEDGER */}
          {activeTab === "overview" && (
            <div className="space-y-6">
              {/* KPI Row */}
              <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
                <div className="rounded-xl border border-zinc-800 bg-zinc-900/50 p-4 space-y-2">
                  <div className="flex items-center justify-between text-xs text-zinc-400">
                    <span>Inference Requests</span>
                    <Activity className="h-4 w-4 text-emerald-400" />
                  </div>
                  <div className="text-2xl font-semibold font-mono tabular-nums text-white">
                    {kpis.total}
                  </div>
                  <div className="text-[11px] text-zinc-400 flex items-center gap-2">
                    <span className="text-emerald-400 font-mono">{kpis.successRate}% ok</span>
                    <span>•</span>
                    <span className="font-mono">{kpis.cacheHitRate}% cache hit</span>
                  </div>
                </div>

                <div className="rounded-xl border border-zinc-800 bg-zinc-900/50 p-4 space-y-2">
                  <div className="flex items-center justify-between text-xs text-zinc-400">
                    <span>Tokens Accounted</span>
                    <Cpu className="h-4 w-4 text-cyan-400" />
                  </div>
                  <div className="text-2xl font-semibold font-mono tabular-nums text-white">
                    {formatCompact(kpis.tokens)}
                  </div>
                  <div className="text-[11px] text-zinc-400 font-mono">
                    {kpis.guardrailHits} guardrail matches • {models.filter((m) => m.is_enabled).length} routes
                  </div>
                </div>

                <div className="rounded-xl border border-zinc-800 bg-zinc-900/50 p-4 space-y-2">
                  <div className="flex items-center justify-between text-xs text-zinc-400">
                    <span>Settled Spend (USD)</span>
                    <DollarSign className="h-4 w-4 text-amber-400" />
                  </div>
                  <div className="text-2xl font-semibold font-mono tabular-nums text-white">
                    {formatUsd(kpis.totalCost)}
                  </div>
                  <div className="text-[11px] text-zinc-400 font-mono">
                    {budgets.length} active budget window{budgets.length === 1 ? "" : "s"}
                  </div>
                </div>

                <div className="rounded-xl border border-zinc-800 bg-zinc-900/50 p-4 space-y-2">
                  <div className="flex items-center justify-between text-xs text-zinc-400">
                    <span>Mean Gateway Latency</span>
                    <Zap className="h-4 w-4 text-violet-400" />
                  </div>
                  <div className="text-2xl font-semibold font-mono tabular-nums text-white">
                    {kpis.avgLatency}ms
                  </div>
                  <div className="text-[11px] text-zinc-400 font-mono">
                    {providers.filter((p) => p.status === "active").length}/{providers.length}{" "}
                    providers active
                  </div>
                </div>
              </div>

              {/* Budgets & Provider Fleet */}
              <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
                <div className="rounded-xl border border-zinc-800 bg-zinc-900/40 p-4 space-y-3">
                  <div className="flex items-center justify-between">
                    <h3 className="text-xs font-semibold uppercase tracking-wider text-zinc-300">
                      Budget Utilization
                    </h3>
                    <span className="text-[11px] font-mono text-zinc-500">
                      Atomic Reservation + Settlement
                    </span>
                  </div>
                  {budgets.length === 0 ? (
                    <p className="text-xs text-zinc-500 py-4">
                      No budgets configured for this organization yet.
                    </p>
                  ) : (
                    <div className="space-y-3">
                      {budgets.map((b) => {
                        const limit = parseFloat(b.limit_usd) || 1;
                        const spent = parseFloat(b.spent_usd) || 0;
                        const reserved = parseFloat(b.reserved_usd) || 0;
                        const pct = Math.min(100, ((spent + reserved) / limit) * 100);
                        return (
                          <div
                            key={b.id}
                            className="rounded-lg border border-zinc-800/80 bg-zinc-950/60 p-3 space-y-2"
                          >
                            <div className="flex items-center justify-between text-xs">
                              <div className="flex items-center gap-2">
                                <span className="font-medium text-zinc-200 capitalize">
                                  {b.scope_type} ({b.period})
                                </span>
                                {b.team_id && (
                                  <span className="text-[11px] px-1.5 py-0.5 rounded bg-zinc-800 text-zinc-300 font-mono">
                                    {teamNameById[b.team_id] || b.team_id.slice(0, 8)}
                                  </span>
                                )}
                                {b.hard_limit && (
                                  <span className="text-[10px] px-1.5 py-0.5 rounded bg-rose-500/10 text-rose-300 border border-rose-500/20">
                                    Hard Cap
                                  </span>
                                )}
                              </div>
                              <span className="font-mono text-zinc-300">
                                {formatUsd(spent)} / {formatUsd(limit)}
                              </span>
                            </div>
                            <div className="h-2 rounded-full bg-zinc-800 overflow-hidden">
                              <div
                                className={`h-full rounded-full transition-all ${
                                  pct >= b.alert_threshold_pct ? "bg-amber-400" : "bg-emerald-400"
                                }`}
                                style={{ width: `${pct}%` }}
                              />
                            </div>
                            <div className="flex justify-between text-[11px] text-zinc-500 font-mono">
                              <span>Reserved: {formatUsd(reserved)}</span>
                              <span>{pct.toFixed(2)}% used</span>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>

                <div className="rounded-xl border border-zinc-800 bg-zinc-900/40 p-4 space-y-3">
                  <div className="flex items-center justify-between">
                    <h3 className="text-xs font-semibold uppercase tracking-wider text-zinc-300">
                      Registered Providers & Routing Fleet
                    </h3>
                    <span className="text-[11px] font-mono text-zinc-500">
                      {policies[0] ? `Default: ${policies[0].strategy}` : "Default: balanced"}
                    </span>
                  </div>
                  {providers.length === 0 ? (
                    <p className="text-xs text-zinc-500 py-4">
                      No providers registered yet. Add OpenAI, Anthropic, or Ollama endpoints.
                    </p>
                  ) : (
                    <div className="space-y-2">
                      {providers.map((p) => {
                        const routeCount = models.filter(
                          (m) => m.provider_id === p.id && m.is_enabled,
                        ).length;
                        return (
                          <div
                            key={p.id}
                            className="flex items-center justify-between rounded-lg border border-zinc-800/80 bg-zinc-950/60 px-3 py-2.5 text-xs"
                          >
                            <div className="space-y-0.5">
                              <div className="flex items-center gap-2">
                                <span className="font-medium text-zinc-100">{p.name}</span>
                                <span className="text-[10px] font-mono uppercase px-1.5 py-0.5 rounded bg-zinc-800 text-zinc-300">
                                  {p.provider_type}
                                </span>
                                {p.has_api_key && (
                                  <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-emerald-500/10 text-emerald-400 border border-emerald-500/20">
                                    AES-GCM
                                  </span>
                                )}
                              </div>
                              <div className="text-[11px] font-mono text-zinc-500">{p.base_url}</div>
                            </div>
                            <div className="text-right font-mono space-y-0.5">
                              <div
                                className={
                                  p.status === "active" ? "text-emerald-400" : "text-zinc-500"
                                }
                              >
                                {p.status} • prio {p.priority}
                              </div>
                              <div className="text-[11px] text-zinc-500">{routeCount} models</div>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              </div>

              {/* Usage Ledger Table */}
              <div className="rounded-xl border border-zinc-800 bg-zinc-900/40 overflow-hidden">
                <div className="px-4 py-3 border-b border-zinc-800 flex flex-wrap items-center justify-between gap-3">
                  <div className="flex items-center gap-2">
                    <Database className="h-4 w-4 text-emerald-400" />
                    <h3 className="text-xs font-semibold uppercase tracking-wider text-zinc-200">
                      Immutable Usage & Settlement Ledger
                    </h3>
                  </div>
                  <div className="flex items-center gap-1.5">
                    {["all", "succeeded", "failed", "rate_limited", "budget_exceeded"].map((st) => (
                      <button
                        key={st}
                        type="button"
                        onClick={() => setUsageFilter(st)}
                        className={`px-2 py-1 rounded text-[11px] font-mono transition ${
                          usageFilter === st
                            ? "bg-zinc-800 text-white"
                            : "text-zinc-400 hover:text-zinc-200"
                        }`}
                      >
                        {st}
                      </button>
                    ))}
                  </div>
                </div>
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-xs">
                    <thead className="bg-zinc-950/70 text-[11px] uppercase tracking-wider text-zinc-500 border-b border-zinc-800">
                      <tr>
                        <th className="px-4 py-2.5">Request ID</th>
                        <th className="px-4 py-2.5">Model Route</th>
                        <th className="px-4 py-2.5">Provider</th>
                        <th className="px-4 py-2.5">Strategy</th>
                        <th className="px-4 py-2.5">Status</th>
                        <th className="px-4 py-2.5 text-right">Tokens</th>
                        <th className="px-4 py-2.5 text-right">Cost</th>
                        <th className="px-4 py-2.5 text-right">Latency</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-zinc-800/60 font-mono">
                      {filteredUsage.length === 0 ? (
                        <tr>
                          <td colSpan={8} className="px-4 py-8 text-center text-zinc-500 font-sans">
                            No ledger records matching filter. Run a request in the Playground to
                            generate live telemetry.
                          </td>
                        </tr>
                      ) : (
                        filteredUsage.map((row) => {
                          const prov = row.provider_id ? providerNameById[row.provider_id] : null;
                          return (
                            <tr key={row.id} className="hover:bg-zinc-900/60">
                              <td className="px-4 py-2.5 text-zinc-300">
                                {row.request_id.slice(0, 16)}
                              </td>
                              <td className="px-4 py-2.5">
                                <span className="text-white">{row.requested_model}</span>
                                {row.upstream_model && (
                                  <span className="text-zinc-500"> → {row.upstream_model}</span>
                                )}
                              </td>
                              <td className="px-4 py-2.5 text-zinc-300">
                                {prov ? prov.name : "—"}
                                {row.failover_attempts > 0 && (
                                  <span className="ml-1.5 text-[10px] px-1 py-0.5 rounded bg-amber-500/15 text-amber-300">
                                    +{row.failover_attempts} failover
                                  </span>
                                )}
                              </td>
                              <td className="px-4 py-2.5 text-zinc-400">
                                {row.routing_strategy}
                                <span className="ml-1 text-[10px] text-zinc-500">
                                  [{row.endpoint_type || "chat_completions"}]
                                </span>
                                {row.is_streaming ? " (sse)" : ""}
                                {row.cache_hit && (
                                  <span className="ml-1.5 text-[10px] px-1 py-0.5 rounded bg-cyan-500/15 text-cyan-300">
                                    cache HIT
                                  </span>
                                )}
                                {row.guardrail_action && row.guardrail_action !== "none" && (
                                  <span className="ml-1.5 text-[10px] px-1 py-0.5 rounded bg-violet-500/15 text-violet-300">
                                    gr:{row.guardrail_action}
                                  </span>
                                )}
                              </td>
                              <td className="px-4 py-2.5">
                                <span
                                  className={`px-1.5 py-0.5 rounded text-[11px] ${
                                    row.status === "succeeded"
                                      ? "bg-emerald-500/10 text-emerald-400"
                                      : row.status === "rate_limited" ||
                                          row.status === "budget_exceeded"
                                        ? "bg-amber-500/10 text-amber-300"
                                        : "bg-rose-500/10 text-rose-400"
                                  }`}
                                >
                                  {row.status} ({row.http_status})
                                </span>
                              </td>
                              <td className="px-4 py-2.5 text-right text-zinc-300">
                                {row.total_tokens}
                                {row.usage_estimated && (
                                  <span className="ml-1 text-[10px] text-amber-400" title="Estimated fallback">
                                    ~est
                                  </span>
                                )}
                              </td>
                              <td className="px-4 py-2.5 text-right text-emerald-300">
                                {formatUsd(row.cost_usd)}
                              </td>
                              <td className="px-4 py-2.5 text-right text-zinc-400">
                                {row.latency_ms}ms
                                {row.ttft_ms !== null ? ` (${row.ttft_ms}ms ttft)` : ""}
                              </td>
                            </tr>
                          );
                        })
                      )}
                    </tbody>
                  </table>
                </div>
              </div>
            </div>
          )}

          {/* TAB 2: INFERENCE PLAYGROUND */}
          {activeTab === "playground" && (
            <div className="grid grid-cols-1 lg:grid-cols-3 gap-5">
              <form
                onSubmit={handleRunPlayground}
                className="lg:col-span-2 rounded-xl border border-zinc-800 bg-zinc-900/40 p-5 space-y-4"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h2 className="text-sm font-semibold text-white">
                    OpenAI-Compatible Inference Console
                  </h2>
                  <div className="flex items-center gap-1.5">
                    {(
                      [
                        ["chat_completions", "/v1/chat/completions"],
                        ["responses", "/v1/responses"],
                        ["embeddings", "/v1/embeddings"],
                      ] as const
                    ).map(([mode, label]) => (
                      <button
                        key={mode}
                        type="button"
                        onClick={() => setPgMode(mode)}
                        className={`px-2 py-1 rounded text-[11px] font-mono border transition ${
                          pgMode === mode
                            ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                            : "border-zinc-800 bg-zinc-950 text-zinc-400 hover:text-zinc-200"
                        }`}
                      >
                        {label}
                      </button>
                    ))}
                  </div>
                </div>

                <div className="grid grid-cols-1 sm:grid-cols-4 gap-3">
                  <div>
                    <label className="block text-[11px] text-zinc-400 mb-1">Logical Model</label>
                    <input
                      value={pgModel}
                      onChange={(e) => setPgModel(e.target.value)}
                      list="model-aliases"
                      placeholder="e.g. mesh-gpt"
                      className="w-full bg-zinc-950 border border-zinc-800 rounded-md px-3 py-2 text-xs font-mono text-zinc-100 focus:outline-none focus:border-emerald-500"
                      required
                    />
                    <datalist id="model-aliases">
                      {uniqueModelAliases.map((alias) => (
                        <option key={alias} value={alias} />
                      ))}
                    </datalist>
                  </div>

                  <div>
                    <label className="block text-[11px] text-zinc-400 mb-1">
                      Routing Override
                    </label>
                    <select
                      value={pgStrategy}
                      onChange={(e) => setPgStrategy(e.target.value)}
                      className="w-full bg-zinc-950 border border-zinc-800 rounded-md px-3 py-2 text-xs text-zinc-100 focus:outline-none focus:border-emerald-500"
                    >
                      <option value="">Policy Default</option>
                      <option value="balanced">balanced</option>
                      <option value="cost">cost</option>
                      <option value="latency">latency</option>
                      <option value="priority">priority</option>
                    </select>
                  </div>

                  <div className="flex items-end pb-1.5">
                    <label className="inline-flex items-center gap-2 text-xs text-zinc-300 cursor-pointer">
                      <input
                        type="checkbox"
                        checked={pgStream}
                        disabled={pgMode === "embeddings"}
                        onChange={(e) => setPgStream(e.target.checked)}
                        className="rounded border-zinc-700 bg-zinc-950 text-emerald-500"
                      />
                      SSE Streaming
                    </label>
                  </div>

                  <div className="flex items-end pb-1.5">
                    <label className="inline-flex items-center gap-2 text-xs text-zinc-300 cursor-pointer">
                      <input
                        type="checkbox"
                        checked={pgCacheBypass}
                        onChange={(e) => setPgCacheBypass(e.target.checked)}
                        className="rounded border-zinc-700 bg-zinc-950 text-amber-500"
                      />
                      Bypass Cache
                    </label>
                  </div>
                </div>

                <div>
                  <label className="block text-[11px] text-zinc-400 mb-1">System Prompt</label>
                  <input
                    value={pgSystem}
                    onChange={(e) => setPgSystem(e.target.value)}
                    className="w-full bg-zinc-950 border border-zinc-800 rounded-md px-3 py-2 text-xs text-zinc-100 focus:outline-none focus:border-emerald-500"
                  />
                </div>

                <div>
                  <label className="block text-[11px] text-zinc-400 mb-1">User Message</label>
                  <textarea
                    rows={4}
                    value={pgPrompt}
                    onChange={(e) => setPgPrompt(e.target.value)}
                    className="w-full bg-zinc-950 border border-zinc-800 rounded-md px-3 py-2 text-xs text-zinc-100 focus:outline-none focus:border-emerald-500"
                    required
                  />
                </div>

                <div className="flex items-center justify-between">
                  <span className="text-[11px] text-zinc-500 font-mono">
                    {inferenceKey
                      ? `Key: ${inferenceKey.slice(0, 18)}...`
                      : serverSession.inferenceConfigured
                        ? "Server proxy key active"
                        : "Inference key required"}
                  </span>
                  <button
                    type="submit"
                    disabled={pgRunning}
                    className="inline-flex items-center gap-2 rounded-md bg-emerald-500 hover:bg-emerald-400 disabled:opacity-50 text-zinc-950 font-semibold text-xs px-4 py-2 transition"
                  >
                    <Play className="h-3.5 w-3.5" />
                    {pgRunning ? "Streaming..." : "Send Completion"}
                  </button>
                </div>

                <div className="rounded-lg border border-zinc-800 bg-zinc-950 p-4 min-h-[140px]">
                  <div className="text-[11px] font-mono text-zinc-500 mb-2">Assistant Output</div>
                  <pre className="whitespace-pre-wrap text-xs font-mono text-zinc-100 leading-relaxed">
                    {pgOutput || "Response output will appear here..."}
                  </pre>
                </div>
              </form>

              <div className="rounded-xl border border-zinc-800 bg-zinc-900/40 p-5 space-y-4">
                <h3 className="text-xs font-semibold uppercase tracking-wider text-zinc-300">
                  Routing & Rate-Limit Headers
                </h3>
                {pgMeta ? (
                  <div className="space-y-2.5 text-xs font-mono">
                    <div className="flex justify-between py-1.5 border-b border-zinc-800/70">
                      <span className="text-zinc-500">HTTP Status</span>
                      <span
                        className={
                          pgMeta.status === 200 ? "text-emerald-400" : "text-rose-400"
                        }
                      >
                        {pgMeta.status}
                      </span>
                    </div>
                    <div className="flex justify-between py-1.5 border-b border-zinc-800/70">
                      <span className="text-zinc-500">Selected Provider</span>
                      <span className="text-white">{pgMeta.provider || "—"}</span>
                    </div>
                    <div className="flex justify-between py-1.5 border-b border-zinc-800/70">
                      <span className="text-zinc-500">Cache Status</span>
                      <span className="text-cyan-300">{pgMeta.cacheStatus || "—"}</span>
                    </div>
                    <div className="flex justify-between py-1.5 border-b border-zinc-800/70">
                      <span className="text-zinc-500">Guardrail Action</span>
                      <span className="text-violet-300">{pgMeta.guardrailAction || "none"}</span>
                    </div>
                    <div className="flex justify-between py-1.5 border-b border-zinc-800/70">
                      <span className="text-zinc-500">Latency</span>
                      <span className="text-zinc-200">{pgMeta.latencyMs ?? "—"} ms</span>
                    </div>
                    <div className="flex justify-between py-1.5 border-b border-zinc-800/70">
                      <span className="text-zinc-500">RPM Remaining</span>
                      <span className="text-zinc-200">{pgMeta.remReq ?? "—"}</span>
                    </div>
                    <div className="flex justify-between py-1.5 border-b border-zinc-800/70">
                      <span className="text-zinc-500">TPM Remaining</span>
                      <span className="text-zinc-200">{pgMeta.remTok ?? "—"}</span>
                    </div>
                    <div className="flex justify-between py-1.5 border-b border-zinc-800/70">
                      <span className="text-zinc-500">Correlation ID</span>
                      <span className="text-zinc-300">{pgMeta.requestId?.slice(0, 14) || "—"}</span>
                    </div>
                    {pgMeta.usage && (
                      <div className="rounded-lg bg-zinc-950 border border-zinc-800 p-3 mt-2 space-y-1">
                        <div className="text-zinc-400">Token Usage</div>
                        <div className="text-emerald-300">
                          prompt={pgMeta.usage.prompt_tokens} • completion=
                          {pgMeta.usage.completion_tokens} • total={pgMeta.usage.total_tokens}
                        </div>
                      </div>
                    )}
                  </div>
                ) : (
                  <p className="text-xs text-zinc-500">
                    Execute a completion request to inspect selected upstream provider, failover
                    outcome, Redis quota headers, and token settlement.
                  </p>
                )}
              </div>
            </div>
          )}

          {/* TAB 3: PROVIDERS & MODELS */}
          {activeTab === "providers" && (
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
              <div className="space-y-4">
                <form
                  onSubmit={handleCreateProvider}
                  className="rounded-xl border border-zinc-800 bg-zinc-900/40 p-4 space-y-3"
                >
                  <h3 className="text-xs font-semibold uppercase tracking-wider text-zinc-200">
                    Register Upstream Provider
                  </h3>
                  <div className="grid grid-cols-2 gap-2.5">
                    <input
                      value={provName}
                      onChange={(e) => setProvName(e.target.value)}
                      placeholder="Provider name (e.g. openai-prod)"
                      className="bg-zinc-950 border border-zinc-800 rounded px-3 py-1.5 text-xs"
                      required
                    />
                    <select
                      value={provType}
                      onChange={(e) =>
                        setProvType(e.target.value as "openai" | "anthropic" | "ollama")
                      }
                      className="bg-zinc-950 border border-zinc-800 rounded px-3 py-1.5 text-xs"
                    >
                      <option value="openai">openai</option>
                      <option value="anthropic">anthropic</option>
                      <option value="ollama">ollama</option>
                    </select>
                  </div>
                  <input
                    value={provUrl}
                    onChange={(e) => setProvUrl(e.target.value)}
                    placeholder="https://api.openai.com"
                    className="w-full bg-zinc-950 border border-zinc-800 rounded px-3 py-1.5 text-xs font-mono"
                    required
                  />
                  <div className="grid grid-cols-3 gap-2.5">
                    <input
                      type="password"
                      value={provKey}
                      onChange={(e) => setProvKey(e.target.value)}
                      placeholder="Upstream API key (optional for Ollama)"
                      className="col-span-2 bg-zinc-950 border border-zinc-800 rounded px-3 py-1.5 text-xs"
                    />
                    <input
                      type="number"
                      value={provPriority}
                      onChange={(e) => setProvPriority(e.target.value)}
                      placeholder="Priority"
                      className="bg-zinc-950 border border-zinc-800 rounded px-3 py-1.5 text-xs font-mono"
                    />
                  </div>
                  <button
                    type="submit"
                    className="inline-flex items-center gap-1.5 rounded bg-emerald-500 hover:bg-emerald-400 text-zinc-950 font-semibold text-xs px-3 py-1.5"
                  >
                    <Plus className="h-3.5 w-3.5" />
                    Save Encrypted Provider
                  </button>
                </form>

                <div className="rounded-xl border border-zinc-800 bg-zinc-900/40 divide-y divide-zinc-800">
                  {providers.map((p) => (
                    <div key={p.id} className="p-3.5 flex items-center justify-between text-xs">
                      <div>
                        <div className="font-medium text-white flex items-center gap-2">
                          <span>{p.name}</span>
                          <span className="font-mono text-[10px] px-1.5 py-0.5 rounded bg-zinc-800 text-zinc-300">
                            {p.provider_type}
                          </span>
                        </div>
                        <div className="font-mono text-[11px] text-zinc-500">{p.base_url}</div>
                      </div>
                      <button
                        type="button"
                        onClick={() => handleToggleProviderStatus(p)}
                        className={`px-2.5 py-1 rounded font-mono text-[11px] border ${
                          p.status === "active"
                            ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                            : "border-zinc-700 bg-zinc-900 text-zinc-400"
                        }`}
                      >
                        {p.status}
                      </button>
                    </div>
                  ))}
                </div>
              </div>

              <div className="space-y-4">
                <form
                  onSubmit={handleCreateModel}
                  className="rounded-xl border border-zinc-800 bg-zinc-900/40 p-4 space-y-3"
                >
                  <h3 className="text-xs font-semibold uppercase tracking-wider text-zinc-200">
                    Add Model Route & Token Pricing
                  </h3>
                  <select
                    value={modProvId}
                    onChange={(e) => setModProvId(e.target.value)}
                    className="w-full bg-zinc-950 border border-zinc-800 rounded px-3 py-1.5 text-xs"
                    required
                  >
                    <option value="">Select Provider...</option>
                    {providers.map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.name} ({p.provider_type})
                      </option>
                    ))}
                  </select>
                  <div className="grid grid-cols-2 gap-2.5">
                    <input
                      value={modPublic}
                      onChange={(e) => setModPublic(e.target.value)}
                      placeholder="Public alias (e.g. mesh-gpt)"
                      className="bg-zinc-950 border border-zinc-800 rounded px-3 py-1.5 text-xs font-mono"
                      required
                    />
                    <input
                      value={modUpstream}
                      onChange={(e) => setModUpstream(e.target.value)}
                      placeholder="Upstream model (e.g. gpt-4o-mini)"
                      className="bg-zinc-950 border border-zinc-800 rounded px-3 py-1.5 text-xs font-mono"
                      required
                    />
                  </div>
                  <div className="grid grid-cols-2 gap-2.5">
                    <input
                      value={modInCost}
                      onChange={(e) => setModInCost(e.target.value)}
                      placeholder="Input $/1M tokens"
                      className="bg-zinc-950 border border-zinc-800 rounded px-3 py-1.5 text-xs font-mono"
                      required
                    />
                    <input
                      value={modOutCost}
                      onChange={(e) => setModOutCost(e.target.value)}
                      placeholder="Output $/1M tokens"
                      className="bg-zinc-950 border border-zinc-800 rounded px-3 py-1.5 text-xs font-mono"
                      required
                    />
                  </div>
                  <button
                    type="submit"
                    className="inline-flex items-center gap-1.5 rounded bg-emerald-500 hover:bg-emerald-400 text-zinc-950 font-semibold text-xs px-3 py-1.5"
                  >
                    <Plus className="h-3.5 w-3.5" />
                    Register Model Route
                  </button>
                </form>

                <div className="rounded-xl border border-zinc-800 bg-zinc-900/40 divide-y divide-zinc-800">
                  {models.map((m) => (
                    <div key={m.id} className="p-3.5 flex items-center justify-between text-xs">
                      <div>
                        <div className="font-mono text-white">
                          {m.public_model}{" "}
                          <span className="text-zinc-500">→ {m.upstream_model}</span>
                        </div>
                        <div className="text-[11px] text-zinc-500 font-mono">
                          Provider: {providerNameById[m.provider_id]?.name || m.provider_id}
                        </div>
                      </div>
                      <div className="text-right font-mono text-[11px] text-emerald-300">
                        <div>in: ${parseFloat(m.input_cost_per_1m_usd).toFixed(2)}/1M</div>
                        <div>out: ${parseFloat(m.output_cost_per_1m_usd).toFixed(2)}/1M</div>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            </div>
          )}

          {/* TAB 4: ROUTING & BUDGETS */}
          {activeTab === "routing" && (
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
              <div className="space-y-4">
                <form
                  onSubmit={handleUpsertPolicy}
                  className="rounded-xl border border-zinc-800 bg-zinc-900/40 p-4 space-y-3"
                >
                  <h3 className="text-xs font-semibold uppercase tracking-wider text-zinc-200">
                    Configure Routing Policy
                  </h3>
                  <div className="grid grid-cols-2 gap-2.5">
                    <input
                      value={polName}
                      onChange={(e) => setPolName(e.target.value)}
                      placeholder="Policy name"
                      className="bg-zinc-950 border border-zinc-800 rounded px-3 py-1.5 text-xs"
                      required
                    />
                    <input
                      value={polPattern}
                      onChange={(e) => setPolPattern(e.target.value)}
                      placeholder="Model pattern (* or alias)"
                      className="bg-zinc-950 border border-zinc-800 rounded px-3 py-1.5 text-xs font-mono"
                      required
                    />
                  </div>
                  <div className="grid grid-cols-2 gap-2.5">
                    <select
                      value={polStrategy}
                      onChange={(e) =>
                        setPolStrategy(
                          e.target.value as "balanced" | "cost" | "latency" | "priority",
                        )
                      }
                      className="bg-zinc-950 border border-zinc-800 rounded px-3 py-1.5 text-xs"
                    >
                      <option value="balanced">balanced (cost + latency + error)</option>
                      <option value="cost">cost (cheapest first)</option>
                      <option value="latency">latency (lowest EWMA)</option>
                      <option value="priority">priority (deterministic)</option>
                    </select>
                    <input
                      type="number"
                      min="0"
                      max="5"
                      value={polMaxFailovers}
                      onChange={(e) => setPolMaxFailovers(e.target.value)}
                      placeholder="Max failovers"
                      className="bg-zinc-950 border border-zinc-800 rounded px-3 py-1.5 text-xs font-mono"
                    />
                  </div>
                  <div className="flex flex-wrap items-center gap-4">
                    <label className="inline-flex items-center gap-2 text-xs text-zinc-300">
                      <input
                        type="checkbox"
                        checked={polFallback}
                        onChange={(e) => setPolFallback(e.target.checked)}
                      />
                      Enable automatic circuit-breaker failover
                    </label>
                    <label className="inline-flex items-center gap-2 text-xs text-zinc-300">
                      <input
                        type="checkbox"
                        checked={polCacheEnabled}
                        onChange={(e) => setPolCacheEnabled(e.target.checked)}
                      />
                      Enable Redis exact-match cache
                    </label>
                    {polCacheEnabled && (
                      <input
                        type="number"
                        min="1"
                        max="86400"
                        value={polCacheTtl}
                        onChange={(e) => setPolCacheTtl(e.target.value)}
                        placeholder="TTL (sec)"
                        className="w-28 bg-zinc-950 border border-zinc-800 rounded px-2.5 py-1 text-xs font-mono"
                      />
                    )}
                  </div>
                  <div>
                    <button
                      type="submit"
                      className="inline-flex items-center gap-1.5 rounded bg-emerald-500 hover:bg-emerald-400 text-zinc-950 font-semibold text-xs px-3 py-1.5"
                    >
                      <CheckCircle2 className="h-3.5 w-3.5" />
                      Save Routing Policy
                    </button>
                  </div>
                </form>

                <div className="rounded-xl border border-zinc-800 bg-zinc-900/40 divide-y divide-zinc-800">
                  {policies.map((pol) => (
                    <div key={pol.id} className="p-3.5 flex items-center justify-between text-xs">
                      <div>
                        <div className="font-medium text-white">
                          {pol.name}{" "}
                          <span className="font-mono text-zinc-400">[{pol.model_pattern}]</span>
                        </div>
                        <div className="text-[11px] font-mono text-zinc-500">
                          fallback={String(pol.fallback_enabled)} • max_failovers=
                          {pol.max_failover_attempts} • cache={String(pol.cache_enabled)} (
                          {pol.cache_ttl_seconds}s)
                        </div>
                      </div>
                      <span className="font-mono px-2 py-0.5 rounded bg-emerald-500/10 text-emerald-300 border border-emerald-500/20">
                        {pol.strategy}
                      </span>
                    </div>
                  ))}
                </div>
              </div>

              <div className="space-y-4">
                <form
                  onSubmit={handleCreateBudget}
                  className="rounded-xl border border-zinc-800 bg-zinc-900/40 p-4 space-y-3"
                >
                  <h3 className="text-xs font-semibold uppercase tracking-wider text-zinc-200">
                    Create Organization / Team Budget
                  </h3>
                  <div className="grid grid-cols-3 gap-2.5">
                    <select
                      value={budScope}
                      onChange={(e) => setBudScope(e.target.value as "organization" | "team")}
                      className="bg-zinc-950 border border-zinc-800 rounded px-3 py-1.5 text-xs"
                    >
                      <option value="organization">organization</option>
                      <option value="team">team</option>
                    </select>
                    <select
                      value={budPeriod}
                      onChange={(e) => setBudPeriod(e.target.value as "monthly" | "daily")}
                      className="bg-zinc-950 border border-zinc-800 rounded px-3 py-1.5 text-xs"
                    >
                      <option value="monthly">monthly (UTC)</option>
                      <option value="daily">daily (UTC)</option>
                    </select>
                    <input
                      value={budLimit}
                      onChange={(e) => setBudLimit(e.target.value)}
                      placeholder="Limit USD"
                      className="bg-zinc-950 border border-zinc-800 rounded px-3 py-1.5 text-xs font-mono"
                      required
                    />
                  </div>
                  {budScope === "team" && (
                    <select
                      value={budTeamId}
                      onChange={(e) => setBudTeamId(e.target.value)}
                      className="w-full bg-zinc-950 border border-zinc-800 rounded px-3 py-1.5 text-xs"
                      required
                    >
                      <option value="">Select Team...</option>
                      {teams.map((t) => (
                        <option key={t.id} value={t.id}>
                          {t.name}
                        </option>
                      ))}
                    </select>
                  )}
                  <button
                    type="submit"
                    className="inline-flex items-center gap-1.5 rounded bg-emerald-500 hover:bg-emerald-400 text-zinc-950 font-semibold text-xs px-3 py-1.5"
                  >
                    <DollarSign className="h-3.5 w-3.5" />
                    Enforce Budget Window
                  </button>
                </form>
              </div>
            </div>
          )}

          {/* TAB 5: GUARDRAILS & WEBHOOKS */}
          {activeTab === "guardrails" && (
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
              <div className="space-y-4">
                <form
                  onSubmit={handleCreateGuardrail}
                  className="rounded-xl border border-zinc-800 bg-zinc-900/40 p-4 space-y-3"
                >
                  <h3 className="text-xs font-semibold uppercase tracking-wider text-zinc-200 flex items-center gap-1.5">
                    <Shield className="h-3.5 w-3.5 text-violet-400" />
                    Guardrail Policy (Zero-Dependency Detectors)
                  </h3>
                  <div className="grid grid-cols-2 gap-2.5">
                    <input
                      value={grName}
                      onChange={(e) => setGrName(e.target.value)}
                      placeholder="Policy name"
                      className="bg-zinc-950 border border-zinc-800 rounded px-3 py-1.5 text-xs"
                      required
                    />
                    <select
                      value={grMode}
                      onChange={(e) => setGrMode(e.target.value as "audit" | "redact" | "block")}
                      className="bg-zinc-950 border border-zinc-800 rounded px-3 py-1.5 text-xs"
                    >
                      <option value="redact">redact (mask PII/secrets)</option>
                      <option value="block">block (HTTP 400)</option>
                      <option value="audit">audit (log metadata)</option>
                    </select>
                  </div>
                  <div className="flex flex-wrap gap-3 text-xs text-zinc-300">
                    <label className="inline-flex items-center gap-1.5">
                      <input
                        type="checkbox"
                        checked={grPiiEmail}
                        onChange={(e) => setGrPiiEmail(e.target.checked)}
                      />
                      Email
                    </label>
                    <label className="inline-flex items-center gap-1.5">
                      <input
                        type="checkbox"
                        checked={grPiiSsn}
                        onChange={(e) => setGrPiiSsn(e.target.checked)}
                      />
                      SSN
                    </label>
                    <label className="inline-flex items-center gap-1.5">
                      <input
                        type="checkbox"
                        checked={grPiiCard}
                        onChange={(e) => setGrPiiCard(e.target.checked)}
                      />
                      Card (Luhn)
                    </label>
                    <label className="inline-flex items-center gap-1.5">
                      <input
                        type="checkbox"
                        checked={grSecretLeak}
                        onChange={(e) => setGrSecretLeak(e.target.checked)}
                      />
                      API Secret Leaks
                    </label>
                    <label className="inline-flex items-center gap-1.5">
                      <input
                        type="checkbox"
                        checked={grApplyOutput}
                        onChange={(e) => setGrApplyOutput(e.target.checked)}
                      />
                      Scan Output
                    </label>
                  </div>
                  <input
                    value={grBlockedTerms}
                    onChange={(e) => setGrBlockedTerms(e.target.value)}
                    placeholder="Comma-separated deny-list terms (optional)"
                    className="w-full bg-zinc-950 border border-zinc-800 rounded px-3 py-1.5 text-xs font-mono"
                  />
                  <button
                    type="submit"
                    className="inline-flex items-center gap-1.5 rounded bg-emerald-500 hover:bg-emerald-400 text-zinc-950 font-semibold text-xs px-3 py-1.5"
                  >
                    <Plus className="h-3.5 w-3.5" />
                    Save Guardrail Policy
                  </button>
                </form>

                <div className="rounded-xl border border-zinc-800 bg-zinc-900/40 divide-y divide-zinc-800">
                  {guardrails.map((gp) => (
                    <div key={gp.id} className="p-3.5 flex items-center justify-between text-xs">
                      <div>
                        <div className="font-medium text-white">
                          {gp.name}{" "}
                          <span className="font-mono text-[11px] px-1.5 py-0.5 rounded bg-violet-500/15 text-violet-300">
                            {gp.mode}
                          </span>
                        </div>
                        <div className="text-[11px] font-mono text-zinc-500">
                          apply_to_output={String(gp.apply_to_output)} • active={String(gp.is_active)}
                        </div>
                      </div>
                      <button
                        type="button"
                        onClick={() => handleDeleteGuardrail(gp.id)}
                        className="inline-flex items-center gap-1 rounded border border-rose-500/30 bg-rose-500/10 px-2 py-1 text-[11px] text-rose-300"
                      >
                        <Trash2 className="h-3 w-3" />
                        Delete
                      </button>
                    </div>
                  ))}
                  {guardrailEvents.slice(0, 5).map((ev) => (
                    <div key={ev.id} className="p-3 flex items-center justify-between text-[11px] font-mono">
                      <span className="text-zinc-300">
                        {ev.direction} • {ev.rule_code} ({ev.match_count} matches)
                      </span>
                      <span className="text-violet-300">{ev.action_taken}</span>
                    </div>
                  ))}
                </div>
              </div>

              <div className="space-y-4">
                {revealedWebhookSecret && (
                  <div className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 p-3 text-xs space-y-1">
                    <div className="font-medium text-emerald-300">
                      Webhook Signing Secret (HMAC-SHA256) — Copy now
                    </div>
                    <div className="font-mono text-zinc-100 break-all">{revealedWebhookSecret}</div>
                  </div>
                )}

                <form
                  onSubmit={handleCreateWebhook}
                  className="rounded-xl border border-zinc-800 bg-zinc-900/40 p-4 space-y-3"
                >
                  <h3 className="text-xs font-semibold uppercase tracking-wider text-zinc-200 flex items-center gap-1.5">
                    <Bell className="h-3.5 w-3.5 text-amber-400" />
                    Register Signed Webhook Endpoint
                  </h3>
                  <div className="grid grid-cols-2 gap-2.5">
                    <input
                      value={whName}
                      onChange={(e) => setWhName(e.target.value)}
                      placeholder="Endpoint label"
                      className="bg-zinc-950 border border-zinc-800 rounded px-3 py-1.5 text-xs"
                      required
                    />
                    <input
                      value={whUrl}
                      onChange={(e) => setWhUrl(e.target.value)}
                      placeholder="https://hooks.example.com/modelmesh"
                      className="bg-zinc-950 border border-zinc-800 rounded px-3 py-1.5 text-xs font-mono"
                      required
                    />
                  </div>
                  <input
                    value={whEvents}
                    onChange={(e) => setWhEvents(e.target.value)}
                    placeholder="Subscribed events (comma-separated)"
                    className="w-full bg-zinc-950 border border-zinc-800 rounded px-3 py-1.5 text-xs font-mono"
                    required
                  />
                  <button
                    type="submit"
                    className="inline-flex items-center gap-1.5 rounded bg-emerald-500 hover:bg-emerald-400 text-zinc-950 font-semibold text-xs px-3 py-1.5"
                  >
                    <Plus className="h-3.5 w-3.5" />
                    Add Webhook Endpoint
                  </button>
                </form>

                <div className="rounded-xl border border-zinc-800 bg-zinc-900/40 divide-y divide-zinc-800">
                  {webhooks.map((wh) => (
                    <div key={wh.id} className="p-3.5 flex items-center justify-between gap-2 text-xs">
                      <div className="min-w-0">
                        <div className="font-medium text-white truncate">{wh.name}</div>
                        <div className="text-[11px] font-mono text-zinc-400 truncate">{wh.url}</div>
                      </div>
                      <div className="flex items-center gap-2 shrink-0">
                        <button
                          type="button"
                          onClick={() => handleTestWebhook(wh.id)}
                          className="rounded border border-zinc-700 bg-zinc-900 hover:bg-zinc-800 px-2 py-1 text-[11px] text-zinc-200"
                        >
                          Test
                        </button>
                        <button
                          type="button"
                          onClick={() => handleDeleteWebhook(wh.id)}
                          className="rounded border border-rose-500/30 bg-rose-500/10 px-2 py-1 text-[11px] text-rose-300"
                        >
                          Delete
                        </button>
                      </div>
                    </div>
                  ))}
                  {webhookDeliveries.slice(0, 6).map((del) => (
                    <div key={del.id} className="p-3 flex items-center justify-between text-[11px] font-mono">
                      <span className="text-zinc-300">
                        {del.event_type} ({del.attempts}/{del.max_attempts})
                      </span>
                      <span
                        className={
                          del.status === "succeeded"
                            ? "text-emerald-400"
                            : del.status === "failed"
                              ? "text-rose-400"
                              : "text-amber-300"
                        }
                      >
                        {del.status}
                        {del.http_status ? ` (${del.http_status})` : ""}
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            </div>
          )}

          {/* TAB 6: TEAMS & API KEYS */}
          {activeTab === "keys" && (
            <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
              <div className="space-y-4">
                <form
                  onSubmit={handleCreateOrg}
                  className="rounded-xl border border-zinc-800 bg-zinc-900/40 p-4 space-y-2.5"
                >
                  <h3 className="text-xs font-semibold uppercase tracking-wider text-zinc-200">
                    New Organization (Bootstrap Admin)
                  </h3>
                  <input
                    value={newOrgName}
                    onChange={(e) => setNewOrgName(e.target.value)}
                    placeholder="Organization name"
                    className="w-full bg-zinc-950 border border-zinc-800 rounded px-3 py-1.5 text-xs"
                    required
                  />
                  <input
                    value={newOrgSlug}
                    onChange={(e) => setNewOrgSlug(e.target.value)}
                    placeholder="slug (lowercase-dashes)"
                    className="w-full bg-zinc-950 border border-zinc-800 rounded px-3 py-1.5 text-xs font-mono"
                    required
                  />
                  <button
                    type="submit"
                    className="inline-flex items-center gap-1.5 rounded bg-zinc-800 hover:bg-zinc-700 text-white text-xs font-medium px-3 py-1.5"
                  >
                    <Plus className="h-3.5 w-3.5" />
                    Create Organization
                  </button>
                </form>

                <form
                  onSubmit={handleCreateTeam}
                  className="rounded-xl border border-zinc-800 bg-zinc-900/40 p-4 space-y-2.5"
                >
                  <h3 className="text-xs font-semibold uppercase tracking-wider text-zinc-200 flex items-center gap-1.5">
                    <Users className="h-3.5 w-3.5 text-cyan-400" />
                    Teams in Active Org
                  </h3>
                  <input
                    value={newTeamName}
                    onChange={(e) => setNewTeamName(e.target.value)}
                    placeholder="Team name"
                    className="w-full bg-zinc-950 border border-zinc-800 rounded px-3 py-1.5 text-xs"
                    required
                  />
                  <input
                    value={newTeamSlug}
                    onChange={(e) => setNewTeamSlug(e.target.value)}
                    placeholder="team-slug"
                    className="w-full bg-zinc-950 border border-zinc-800 rounded px-3 py-1.5 text-xs font-mono"
                    required
                  />
                  <button
                    type="submit"
                    className="inline-flex items-center gap-1.5 rounded bg-zinc-800 hover:bg-zinc-700 text-white text-xs font-medium px-3 py-1.5"
                  >
                    <Plus className="h-3.5 w-3.5" />
                    Create Team
                  </button>
                  <div className="pt-2 space-y-1 text-xs">
                    {teams.map((t) => (
                      <div
                        key={t.id}
                        className="flex justify-between px-2 py-1 rounded bg-zinc-950/60 border border-zinc-800/70"
                      >
                        <span>{t.name}</span>
                        <span className="font-mono text-zinc-500">{t.slug}</span>
                      </div>
                    ))}
                  </div>
                </form>
              </div>

              <div className="lg:col-span-2 space-y-4">
                <form
                  onSubmit={handleCreateKey}
                  className="rounded-xl border border-zinc-800 bg-zinc-900/40 p-4 space-y-3"
                >
                  <h3 className="text-xs font-semibold uppercase tracking-wider text-zinc-200">
                    Issue Scoped API Key
                  </h3>
                  <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
                    <input
                      value={keyName}
                      onChange={(e) => setKeyName(e.target.value)}
                      placeholder="Key label (e.g. prod-gateway)"
                      className="bg-zinc-950 border border-zinc-800 rounded px-3 py-1.5 text-xs"
                      required
                    />
                    <select
                      value={keyScope}
                      onChange={(e) =>
                        setKeyScope(e.target.value as "inference:execute" | "org:admin")
                      }
                      className="bg-zinc-950 border border-zinc-800 rounded px-3 py-1.5 text-xs font-mono"
                    >
                      <option value="inference:execute">inference:execute</option>
                      <option value="org:admin">org:admin</option>
                    </select>
                    <select
                      value={keyTeamId}
                      onChange={(e) => setKeyTeamId(e.target.value)}
                      className="bg-zinc-950 border border-zinc-800 rounded px-3 py-1.5 text-xs"
                    >
                      <option value="">Organization-wide</option>
                      {teams.map((t) => (
                        <option key={t.id} value={t.id}>
                          Team: {t.name}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div className="grid grid-cols-2 sm:grid-cols-3 gap-2.5">
                    <input
                      type="number"
                      value={keyRpm}
                      onChange={(e) => setKeyRpm(e.target.value)}
                      placeholder="RPM limit"
                      className="bg-zinc-950 border border-zinc-800 rounded px-3 py-1.5 text-xs font-mono"
                    />
                    <input
                      type="number"
                      value={keyTpm}
                      onChange={(e) => setKeyTpm(e.target.value)}
                      placeholder="TPM limit"
                      className="bg-zinc-950 border border-zinc-800 rounded px-3 py-1.5 text-xs font-mono"
                    />
                    <button
                      type="submit"
                      className="inline-flex items-center justify-center gap-1.5 rounded bg-emerald-500 hover:bg-emerald-400 text-zinc-950 font-semibold text-xs px-3 py-1.5"
                    >
                      <KeyRound className="h-3.5 w-3.5" />
                      Issue Key
                    </button>
                  </div>
                </form>

                <div className="rounded-xl border border-zinc-800 bg-zinc-900/40 divide-y divide-zinc-800">
                  {apiKeys.map((k) => (
                    <div key={k.id} className="p-3.5 flex items-center justify-between gap-3 text-xs">
                      <div className="space-y-0.5">
                        <div className="flex items-center gap-2">
                          <span className="font-medium text-white">{k.name}</span>
                          <span className="font-mono text-[11px] text-zinc-400">
                            {k.key_prefix}…
                          </span>
                          <span
                            className={`text-[10px] font-mono px-1.5 py-0.5 rounded ${
                              k.status === "active"
                                ? "bg-emerald-500/10 text-emerald-400"
                                : "bg-rose-500/10 text-rose-400"
                            }`}
                          >
                            {k.status}
                          </span>
                        </div>
                        <div className="text-[11px] font-mono text-zinc-500">
                          scopes={k.scopes.join(",")} • RPM={k.rate_limit_rpm ?? "org default"} •
                          TPM={k.rate_limit_tpm ?? "org default"}
                        </div>
                      </div>
                      {k.status === "active" && (
                        <div className="flex items-center gap-2">
                          <button
                            type="button"
                            onClick={() => handleRotateKey(k.id)}
                            className="inline-flex items-center gap-1 rounded border border-zinc-700 bg-zinc-900 hover:bg-zinc-800 px-2 py-1 text-[11px] text-zinc-200"
                          >
                            <RotateCw className="h-3 w-3" />
                            Rotate
                          </button>
                          <button
                            type="button"
                            onClick={() => handleRevokeKey(k.id)}
                            className="inline-flex items-center gap-1 rounded border border-rose-500/30 bg-rose-500/10 hover:bg-rose-500/20 px-2 py-1 text-[11px] text-rose-300"
                          >
                            <Trash2 className="h-3 w-3" />
                            Revoke
                          </button>
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              </div>
            </div>
          )}
        </main>
      </div>

      {/* Credentials Modal */}
      {showAuthModal && (
        <div className="fixed inset-0 z-50 bg-black/70 backdrop-blur-sm flex items-center justify-center p-4">
          <form
            onSubmit={handleSaveCredentials}
            className="w-full max-w-md rounded-xl border border-zinc-800 bg-zinc-900 p-5 space-y-4 shadow-2xl"
          >
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-semibold text-white">Control Plane Credentials</h3>
              <button
                type="button"
                onClick={() => setShowAuthModal(false)}
                className="text-xs text-zinc-400 hover:text-white"
              >
                Cancel
              </button>
            </div>
            <div className="space-y-3">
              <div>
                <label className="block text-[11px] text-zinc-400 mb-1">
                  Admin Token (`Bootstrap Token` or `org:admin` API key)
                </label>
                <input
                  type="password"
                  value={draftAdminToken}
                  onChange={(e) => setDraftAdminToken(e.target.value)}
                  placeholder="mm_admin_... or mm_live_..."
                  className="w-full bg-zinc-950 border border-zinc-800 rounded px-3 py-2 text-xs font-mono text-zinc-100"
                />
              </div>
              <div>
                <label className="block text-[11px] text-zinc-400 mb-1">
                  Inference API Key (`inference:execute` scope, optional)
                </label>
                <input
                  type="password"
                  value={draftInferenceKey}
                  onChange={(e) => setDraftInferenceKey(e.target.value)}
                  placeholder="mm_live_..."
                  className="w-full bg-zinc-950 border border-zinc-800 rounded px-3 py-2 text-xs font-mono text-zinc-100"
                />
              </div>
            </div>
            <div className="flex justify-end gap-2 pt-2">
              <button
                type="submit"
                className="rounded-md bg-emerald-500 hover:bg-emerald-400 text-zinc-950 font-semibold text-xs px-4 py-2"
              >
                Save & Connect
              </button>
            </div>
          </form>
        </div>
      )}
    </div>
  );
}
