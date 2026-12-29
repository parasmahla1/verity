export type JsonValue =
  null | string | number | boolean | JsonValue[] | { [key: string]: JsonValue };

export type JsonRequest = {
  body?: JsonValue;
  headers?: HeadersInit;
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  signal?: AbortSignal;
};

export class ApiHttpError extends Error {
  constructor(
    public readonly status: number,
    public readonly requestId: string | null,
    public readonly code: string,
    message: string,
  ) {
    super(message);
    this.name = "ApiHttpError";
  }
}

export async function requestJsonAt<T>(
  url: string,
  { body, headers: inputHeaders, method = "GET", signal }: JsonRequest = {},
): Promise<T> {
  const headers = new Headers(inputHeaders);
  headers.set("Accept", "application/json");
  if (body !== undefined) {
    headers.set("Content-Type", "application/json");
  }

  const response = await fetch(url, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
    signal,
    cache: "no-store",
    redirect: "error",
  });

  if (!response.ok) {
    const body = await response.json().catch(() => null);
    const error = body?.error;
    throw new ApiHttpError(
      response.status,
      response.headers.get("X-Request-ID"),
      typeof error?.code === "string" ? error.code : `http_${response.status}`,
      typeof error?.message === "string"
        ? error.message
        : `Request failed (HTTP ${response.status}).`,
    );
  }

  return response.status === 204
    ? (undefined as T)
    : ((await response.json()) as T);
}
