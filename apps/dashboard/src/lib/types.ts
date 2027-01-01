export interface DependencyCheck {
  status: string;
  latency_ms: number;
  error: string | null;
}

export interface HealthReadyResponse {
  status: string;
  checks: Record<string, DependencyCheck>;
}

export interface Organization {
  id: string;
  name: string;
  slug: string;
  status: "active" | "suspended";
  default_rpm: number;
  default_tpm: number;
  created_at: string;
  updated_at: string;
}

export interface Team {
  id: string;
  organization_id: string;
  name: string;
  slug: string;
  status: "active" | "suspended";
  created_at: string;
  updated_at: string;
}

export interface ApiKeyItem {
  id: string;
  organization_id: string;
  team_id: string | null;
  name: string;
  key_prefix: string;
  scopes: string[];
  status: "active" | "revoked" | "expired";
  rate_limit_rpm: number | null;
  rate_limit_tpm: number | null;
  expires_at: string | null;
  revoked_at: string | null;
  last_used_at: string | null;
  created_at: string;
  api_key?: string;
}

export interface ProviderItem {
  id: string;
  organization_id: string;
  name: string;
  provider_type: "openai" | "anthropic" | "ollama";
  base_url: string;
  has_api_key: boolean;
  config_json: Record<string, unknown>;
  priority: number;
  status: "active" | "disabled";
  created_at: string;
  updated_at: string;
}

export interface ModelRoute {
  id: string;
  organization_id: string;
  provider_id: string;
  public_model: string;
  upstream_model: string;
  capabilities: Record<string, unknown>;
  input_cost_per_1m_usd: string;
  output_cost_per_1m_usd: string;
  weight: number;
  is_enabled: boolean;
  created_at: string;
  updated_at: string;
}

export interface RoutingPolicy {
  id: string;
  organization_id: string;
  team_id: string | null;
  name: string;
  model_pattern: string;
  strategy: "cost" | "latency" | "balanced" | "priority";
  fallback_enabled: boolean;
  max_failover_attempts: number;
  weights_json: Record<string, number>;
  cache_enabled: boolean;
  cache_ttl_seconds: number;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface BudgetItem {
  id: string;
  organization_id: string;
  team_id: string | null;
  scope_type: "organization" | "team";
  period: "daily" | "monthly";
  period_start: string;
  period_end: string;
  limit_usd: string;
  reserved_usd: string;
  spent_usd: string;
  hard_limit: boolean;
  alert_threshold_pct: number;
  created_at: string;
  updated_at: string;
}

export interface UsageLedgerItem {
  id: string;
  request_id: string;
  trace_id: string | null;
  organization_id: string;
  team_id: string | null;
  api_key_id: string;
  provider_id: string | null;
  model_id: string | null;
  requested_model: string;
  upstream_model: string | null;
  routing_strategy: string;
  endpoint_type: "chat_completions" | "embeddings" | "responses";
  is_streaming: boolean;
  cache_hit: boolean;
  guardrail_action: "none" | "audit" | "redact" | "block";
  status: string;
  http_status: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  cost_usd: string;
  usage_estimated: boolean;
  latency_ms: number;
  ttft_ms: number | null;
  failover_attempts: number;
  error_code: string | null;
  created_at: string;
}

export interface GuardrailPolicyItem {
  id: string;
  organization_id: string;
  team_id: string | null;
  name: string;
  mode: "audit" | "redact" | "block";
  apply_to_output: boolean;
  rules_json: Record<string, unknown>;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface GuardrailEventItem {
  id: string;
  request_id: string;
  organization_id: string;
  team_id: string | null;
  policy_id: string | null;
  direction: "input" | "output";
  rule_code: string;
  action_taken: "audit" | "redact" | "block";
  match_count: number;
  created_at: string;
}

export interface WebhookEndpointItem {
  id: string;
  organization_id: string;
  name: string;
  url: string;
  has_secret: boolean;
  subscribed_events: string[];
  is_enabled: boolean;
  created_at: string;
  updated_at: string;
  signing_secret?: string;
}

export interface WebhookDeliveryItem {
  id: string;
  organization_id: string;
  webhook_endpoint_id: string;
  idempotency_key: string;
  event_type: string;
  payload_json: Record<string, unknown>;
  status: "pending" | "succeeded" | "failed";
  attempts: number;
  max_attempts: number;
  http_status: number | null;
  last_error: string | null;
  next_attempt_at: string | null;
  delivered_at: string | null;
  created_at: string;
  updated_at: string;
}
