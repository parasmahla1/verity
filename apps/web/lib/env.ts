import "server-only";

export function getApiBaseUrl(): string {
  const url = new URL(
    process.env.VERITY_API_BASE_URL ?? "http://127.0.0.1:8000",
  );
  if (
    !["http:", "https:"].includes(url.protocol) ||
    url.pathname !== "/" ||
    url.username ||
    url.password ||
    url.search ||
    url.hash
  ) {
    throw new Error("VERITY_API_BASE_URL must be an HTTP origin");
  }
  return url.origin;
}
