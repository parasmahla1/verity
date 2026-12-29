import "server-only";

import { getApiBaseUrl } from "@/lib/env";

type JsonValue =
  null | string | number | boolean | JsonValue[] | { [key: string]: JsonValue };

type JsonRequest = {
  body?: JsonValue;
  headers?: HeadersInit;
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  signal?: AbortSignal;
};

export class ApiHttpError extends Error {
  constructor(
    public readonly status: number,
    public readonly requestId: string | null,
  ) {
    super(`Backend returned HTTP ${status}`);
    this.name = "ApiHttpError";
  }
}

export async function requestJson<T>(
  path: `/${string}`,
  { body, headers: inputHeaders, method = "GET", signal }: JsonRequest = {},
): Promise<T> {
  const headers = new Headers(inputHeaders);
  headers.set("Accept", "application/json");
  if (body !== undefined) {
    headers.set("Content-Type", "application/json");
  }

  const response = await fetch(`${getApiBaseUrl()}${path}`, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
    signal,
    cache: "no-store",
  });

  if (!response.ok) {
    throw new ApiHttpError(
      response.status,
      response.headers.get("X-Request-ID"),
    );
  }

  return (await response.json()) as T;
}
