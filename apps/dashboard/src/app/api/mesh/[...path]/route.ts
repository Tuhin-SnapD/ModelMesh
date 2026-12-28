import { NextRequest } from "next/server";

const UPSTREAM_BASE = (
  process.env.MODELMESH_API_URL || "http://127.0.0.1:8000"
).replace(/\/+$/, "");

const FORWARDED_RESPONSE_HEADERS = [
  "content-type",
  "x-request-id",
  "x-modelmesh-provider",
  "x-ratelimit-remaining-requests",
  "x-ratelimit-remaining-tokens",
  "retry-after",
  "cache-control",
];

async function proxyRequest(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> },
): Promise<Response> {
  const { path } = await context.params;
  const targetPath = path.join("/");
  const search = request.nextUrl.search;
  const targetUrl = `${UPSTREAM_BASE}/${targetPath}${search}`;

  const headers = new Headers();
  const auth = request.headers.get("authorization");
  if (auth) {
    headers.set("authorization", auth);
  } else if (targetPath.startsWith("v1/admin") && process.env.MODELMESH_DEV_ADMIN_TOKEN) {
    headers.set("authorization", `Bearer ${process.env.MODELMESH_DEV_ADMIN_TOKEN}`);
  } else if (targetPath.startsWith("v1/") && process.env.MODELMESH_DEV_INFERENCE_KEY) {
    headers.set("authorization", `Bearer ${process.env.MODELMESH_DEV_INFERENCE_KEY}`);
  }
  const contentType = request.headers.get("content-type");
  if (contentType) headers.set("content-type", contentType);
  const strategy = request.headers.get("x-modelmesh-routing-strategy");
  if (strategy) headers.set("x-modelmesh-routing-strategy", strategy);
  const reqId = request.headers.get("x-request-id");
  if (reqId) headers.set("x-request-id", reqId);

  const hasBody = request.method !== "GET" && request.method !== "HEAD";
  const body = hasBody ? await request.arrayBuffer() : undefined;

  try {
    const upstream = await fetch(targetUrl, {
      method: request.method,
      headers,
      body,
      cache: "no-store",
    });

    const respHeaders = new Headers();
    for (const name of FORWARDED_RESPONSE_HEADERS) {
      const val = upstream.headers.get(name);
      if (val) respHeaders.set(name, val);
    }

    return new Response(upstream.body, {
      status: upstream.status,
      headers: respHeaders,
    });
  } catch (err) {
    const message =
      err instanceof Error ? err.message : "Unable to reach ModelMesh API";
    return Response.json(
      {
        error: {
          message: `Control plane proxy error: ${message}`,
          type: "service_unavailable_error",
          param: null,
          code: "upstream_unreachable",
          request_id: null,
        },
      },
      { status: 503 },
    );
  }
}

export async function GET(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> },
) {
  return proxyRequest(request, context);
}

export async function POST(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> },
) {
  return proxyRequest(request, context);
}

export async function PATCH(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> },
) {
  return proxyRequest(request, context);
}

export async function DELETE(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> },
) {
  return proxyRequest(request, context);
}
