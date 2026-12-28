export class ApiRequestError extends Error {
  status: number;
  code: string;
  requestId: string | null;

  constructor(message: string, status: number, code: string, requestId: string | null) {
    super(message);
    this.status = status;
    this.code = code;
    this.requestId = requestId;
  }
}

export async function meshFetch<T>(
  path: string,
  options: {
    method?: string;
    token?: string;
    body?: unknown;
    headers?: Record<string, string>;
  } = {},
): Promise<T> {
  const headers: Record<string, string> = {
    ...(options.headers || {}),
  };
  if (options.token) {
    headers["Authorization"] = `Bearer ${options.token}`;
  }
  if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
  }

  const res = await fetch(`/api/mesh/${path.replace(/^\/+/, "")}`, {
    method: options.method || "GET",
    headers,
    body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
    cache: "no-store",
  });

  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const errObj = (data as { error?: { message?: string; code?: string; request_id?: string } })
      .error;
    throw new ApiRequestError(
      errObj?.message || `Request failed with HTTP ${res.status}`,
      res.status,
      errObj?.code || "http_error",
      errObj?.request_id || res.headers.get("x-request-id"),
    );
  }
  return data as T;
}
