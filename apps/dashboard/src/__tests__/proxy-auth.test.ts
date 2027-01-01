import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import { GET as proxyGet, POST as proxyPost } from "@/app/api/mesh/[...path]/route";
import { GET as sessionGet } from "@/app/api/mesh/session/route";

describe("Control plane API proxy auth boundaries", () => {
  const originalEnv = process.env;

  afterEach(() => {
    process.env = { ...originalEnv };
    vi.restoreAllMocks();
  });

  it("disables dev env auth fallback in production and rejects unauthenticated requests with 401", async () => {
    process.env = {
      ...originalEnv,
      NODE_ENV: "production",
      MODELMESH_DEV_ADMIN_TOKEN: "secret_dev_admin_token",
      MODELMESH_DEV_INFERENCE_KEY: "mm_live_dev_inf_key",
    };

    const sessionRes = await sessionGet();
    const sessionBody = await sessionRes.json();
    expect(sessionBody).toEqual({
      adminConfigured: false,
      inferenceConfigured: false,
    });
    expect(JSON.stringify(sessionBody)).not.toContain("secret_dev_admin_token");

    const fetchSpy = vi.spyOn(globalThis, "fetch");
    const req = new NextRequest("http://localhost:3002/api/mesh/v1/admin/organizations", {
      headers: {
        cookie: "mm_dev_session=forged-admin; MODELMESH_DEV_ADMIN_TOKEN=forged",
      },
    });
    const res = await proxyGet(req, {
      params: Promise.resolve({ path: ["v1", "admin", "organizations"] }),
    });

    expect(res.status).toBe(401);
    const body = await res.json();
    expect(body.error.code).toBe("authentication_required");
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("forwards explicit bearer auth and M2 cache/guardrail headers in production", async () => {
    process.env = {
      ...originalEnv,
      NODE_ENV: "production",
    };
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ object: "list", data: [] }), {
        status: 200,
        headers: {
          "content-type": "application/json",
          "x-modelmesh-provider": "cache",
          "x-modelmesh-cache-status": "HIT",
          "x-modelmesh-guardrail-action": "redact",
          "x-request-id": "req-123",
        },
      }),
    );

    const req = new NextRequest("http://localhost:3002/api/mesh/v1/embeddings", {
      method: "POST",
      headers: {
        authorization: "Bearer mm_live_real_key",
        "content-type": "application/json",
        "x-modelmesh-cache": "bypass",
      },
      body: JSON.stringify({ model: "text-embedding-3-small", input: "hello" }),
    });

    const res = await proxyPost(req, {
      params: Promise.resolve({ path: ["v1", "embeddings"] }),
    });

    expect(res.status).toBe(200);
    expect(res.headers.get("x-modelmesh-cache-status")).toBe("HIT");
    expect(res.headers.get("x-modelmesh-guardrail-action")).toBe("redact");
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const forwardedHeaders = fetchMock.mock.calls[0][1]?.headers as Headers;
    expect(forwardedHeaders.get("authorization")).toBe("Bearer mm_live_real_key");
    expect(forwardedHeaders.get("x-modelmesh-cache")).toBe("bypass");
  });

  it("uses dev token only in non-production and rejects inference fallback on admin routes", async () => {
    process.env = {
      ...originalEnv,
      NODE_ENV: "test",
      MODELMESH_DEV_INFERENCE_KEY: "mm_live_inf_only",
    };
    delete process.env.MODELMESH_DEV_ADMIN_TOKEN;

    const fetchSpy = vi.spyOn(globalThis, "fetch");
    const adminReq = new NextRequest("http://localhost:3002/api/mesh/v1/admin/providers");
    const adminRes = await proxyGet(adminReq, {
      params: Promise.resolve({ path: ["v1", "admin", "providers"] }),
    });
    expect(adminRes.status).toBe(401);
    expect(fetchSpy).not.toHaveBeenCalled();
  });
});
