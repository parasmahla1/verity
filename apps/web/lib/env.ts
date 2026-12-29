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

export function getUploadConfig() {
  const url = new URL(
    process.env.VERITY_UPLOAD_API_URL ?? "http://localhost:8000",
  );
  if (
    !["http:", "https:"].includes(url.protocol) ||
    url.pathname !== "/" ||
    url.username ||
    url.password ||
    url.search ||
    url.hash
  ) {
    throw new Error("VERITY_UPLOAD_API_URL must be an HTTP origin");
  }

  const maxSize = Number(
    process.env.MAX_DOCUMENT_SIZE_BYTES || 25 * 1024 * 1024,
  );
  const concurrency = Number(process.env.DOCUMENT_UPLOAD_CONCURRENCY || 3);
  if (
    !Number.isInteger(maxSize) ||
    maxSize < 64 ||
    maxSize > 100 * 1024 * 1024 ||
    !Number.isInteger(concurrency) ||
    concurrency < 1 ||
    concurrency > 16
  ) {
    throw new Error("Invalid document upload limits");
  }
  return { apiOrigin: url.origin, maxSize, concurrency };
}
