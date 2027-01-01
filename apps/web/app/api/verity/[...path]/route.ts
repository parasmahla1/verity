import { NextResponse, type NextRequest } from "next/server";

import {
  apiError,
  ApiHttpError,
  type JsonRequest,
  type JsonValue,
} from "@/lib/api-client";
import { webOrigin } from "@/lib/clerk-config";
import {
  authenticatedDownload,
  authenticatedJson,
  authenticatedResearch,
} from "@/lib/server-api";
import { isWorkspaceRoute } from "@/lib/workspace-routes";

const cacheHeaders = { "Cache-Control": "private, no-store" };

function error(
  status: number,
  code: string,
  message: string,
  requestId: string | null = null,
) {
  const headers = new Headers(cacheHeaders);
  if (requestId) headers.set("X-Request-ID", requestId);
  return NextResponse.json({ error: { code, message } }, { status, headers });
}

async function route(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> },
) {
  const { path } = await context.params;
  const resource = path.join("/");
  const method = request.method;
  if (!isWorkspaceRoute(method, path))
    return error(404, "not_found", "Resource not found.");
  if (
    method !== "GET" &&
    method !== "HEAD" &&
    request.headers.get("origin") !== webOrigin()
  ) {
    return error(403, "origin_denied", "This request must come from Verity.");
  }

  try {
    if (
      method === "HEAD" ||
      (method === "GET" && /\/(?:download|content)$/.test(resource))
    ) {
      const forwarded = new Headers();
      if (resource.endsWith("/content")) {
        for (const name of ["range", "if-range"]) {
          const value = request.headers.get(name);
          if (value !== null) forwarded.set(name, value);
        }
      }
      const upstream = await authenticatedDownload(
        `/api/v1/${resource}`,
        method,
        request.signal,
        forwarded,
      );
      if (!upstream.ok && upstream.status !== 416) {
        throw apiError(
          upstream.status,
          upstream.headers.get("X-Request-ID"),
          await upstream.json().catch(() => null),
        );
      }
      const headers = new Headers(cacheHeaders);
      for (const name of [
        "content-type",
        "content-disposition",
        "content-length",
        "content-range",
        "accept-ranges",
        "etag",
        "x-content-type-options",
        "x-request-id",
      ]) {
        const value = upstream.headers.get(name);
        if (value !== null) headers.set(name, value);
      }
      return new NextResponse(upstream.body, {
        status: upstream.status,
        headers,
      });
    }
    if (method === "POST" && resource.endsWith("/messages")) {
      const upstream = await authenticatedResearch(
        `/api/v1/${resource}`,
        await boundedResearchBody(request),
        request.signal,
      );
      if (!upstream.ok) {
        throw apiError(
          upstream.status,
          upstream.headers.get("X-Request-ID"),
          await upstream.json().catch(() => null),
        );
      }
      return new NextResponse(upstream.body, {
        headers: {
          ...cacheHeaders,
          "Content-Type": "text/event-stream",
          "X-Accel-Buffering": "no",
        },
      });
    }
    return await jsonRoute(request, method, resource);
  } catch (reason) {
    if (reason instanceof ApiHttpError) {
      return error(
        reason.status,
        reason.code,
        reason.message,
        reason.requestId,
      );
    }
    return error(
      502,
      "api_unavailable",
      "The Verity API is unavailable. Try again shortly.",
    );
  }
}

async function boundedResearchBody(request: NextRequest) {
  const reader = request.body?.getReader();
  if (!reader) return "";
  const decoder = new TextDecoder();
  let body = "";
  let bytes = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) return body + decoder.decode();
      bytes += value.byteLength;
      if (bytes > 24_000) {
        await reader.cancel();
        throw new ApiHttpError(
          413,
          null,
          "request_too_large",
          "The research request is too large.",
        );
      }
      body += decoder.decode(value, { stream: true });
    }
  } finally {
    reader.releaseLock();
  }
}

async function jsonRoute(
  request: NextRequest,
  method: JsonRequest["method"],
  resource: string,
) {
  const options: JsonRequest = { method };
  if (
    method === "PATCH" ||
    (method === "POST" &&
      !resource.endsWith("/leave") &&
      !resource.endsWith("/reprocess"))
  ) {
    try {
      options.body = (await request.json()) as JsonValue;
    } catch {
      return error(422, "invalid_json", "A valid JSON request is required.");
    }
  }

  const query = new URLSearchParams();
  if (
    method === "GET" &&
    /\/(?:documents|chunk-sets|chunks|embedding-sets|conversations|messages)$/.test(
      resource,
    )
  ) {
    const names = resource.endsWith("/research/documents")
      ? ["page", "strategy"]
      : resource.endsWith("/documents")
        ? ["page", "page_size", "q", "storage_status"]
        : ["page", "page_size"];
    for (const name of names) {
      const value = request.nextUrl.searchParams.get(name);
      if (value !== null) query.set(name, value);
    }
  }
  const data = await authenticatedJson<JsonValue | undefined>(
    `/api/v1/${resource}${query.size ? `?${query}` : ""}`,
    options,
  );
  return data === undefined
    ? new NextResponse(null, { status: 204, headers: cacheHeaders })
    : NextResponse.json(data, {
        status: resource.endsWith("/reprocess")
          ? 202
          : method === "POST"
            ? 201
            : 200,
        headers: cacheHeaders,
      });
}

export {
  route as GET,
  route as HEAD,
  route as POST,
  route as PATCH,
  route as DELETE,
};
