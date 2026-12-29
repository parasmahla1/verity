import { NextResponse, type NextRequest } from "next/server";

import {
  ApiHttpError,
  type JsonRequest,
  type JsonValue,
} from "@/lib/api-client";
import { webOrigin } from "@/lib/clerk-config";
import { authenticatedJson } from "@/lib/server-api";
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
  if (method !== "GET" && request.headers.get("origin") !== webOrigin()) {
    return error(403, "origin_denied", "This request must come from Verity.");
  }

  const options: JsonRequest = { method };
  if (
    method === "PATCH" ||
    (method === "POST" && !resource.endsWith("/leave"))
  ) {
    try {
      options.body = (await request.json()) as JsonValue;
    } catch {
      return error(422, "invalid_json", "A valid JSON request is required.");
    }
  }

  try {
    const data = await authenticatedJson<JsonValue | undefined>(
      `/api/v1/${resource}`,
      options,
    );
    return data === undefined
      ? new NextResponse(null, { status: 204, headers: cacheHeaders })
      : NextResponse.json(data, {
          status: method === "POST" ? 201 : 200,
          headers: cacheHeaders,
        });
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

export { route as GET, route as POST, route as PATCH, route as DELETE };
