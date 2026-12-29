import { ApiHttpError, apiError } from "@/lib/api-client";
import { keys, type Role } from "@/lib/workspaces";

export type StorageStatus =
  "uploading" | "uploaded" | "upload_failed" | "deleting" | "delete_failed";

export type Document = {
  id: string;
  name: string;
  original_filename: string;
  content_type: "application/pdf";
  size_bytes: number;
  storage_status: StorageStatus;
  ingestion_status: "not_started";
  failure_code: string | null;
  created_at: string;
  updated_at: string;
  uploaded_at: string | null;
};

export type DocumentPage = {
  items: Document[];
  page: number;
  page_size: number;
  has_more: boolean;
};

export type UploadConfig = {
  apiOrigin: string;
  maxSize: number;
  concurrency: number;
};

export const storageLabels: Record<StorageStatus, string> = {
  uploading: "Upload incomplete",
  uploaded: "Uploaded",
  upload_failed: "Upload failed",
  deleting: "Deletion incomplete",
  delete_failed: "Deletion failed",
};

export function canManageDocuments(role: Role) {
  return role === "owner" || role === "editor";
}

export function documentKeys(user: string, workspace: string) {
  const root = [...keys.workspace(user, workspace), "documents"] as const;
  return {
    root,
    list: (query: string, page: number, status: string) =>
      [...root, "list", { query, page, status }] as const,
    item: (id: string) => [...root, "item", id] as const,
  };
}

export function formatSize(bytes: number) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`;
}

export function validateSelection(
  file: File,
  maxSize: number,
): string | undefined {
  if (!file.name.toLowerCase().endsWith(".pdf")) return "Choose a PDF file.";
  if (file.type && file.type !== "application/pdf")
    return "The file must have a PDF media type.";
  if (!file.size) return "The file is empty.";
  if (file.size > maxSize)
    return `The file exceeds the ${formatSize(maxSize)} limit.`;
}

export function uploadPdf(
  url: string,
  file: File,
  token: string,
  signal: AbortSignal,
  progress: (value: number) => void,
): Promise<Document> {
  return new Promise((resolve, reject) => {
    signal.throwIfAborted();
    const request = new XMLHttpRequest();
    request.open("POST", url);
    request.responseType = "json";
    request.timeout = 150000;
    request.setRequestHeader("Authorization", `Bearer ${token}`);
    const abort = () => request.abort();
    signal.addEventListener("abort", abort, { once: true });
    request.onloadend = () => signal.removeEventListener("abort", abort);
    request.upload.onprogress = (event) => {
      if (event.lengthComputable)
        progress(Math.round((event.loaded / event.total) * 100));
    };
    request.onabort = () =>
      reject(new DOMException("Upload cancelled", "AbortError"));
    request.onerror = () => reject(new Error("The upload connection failed."));
    request.ontimeout = () =>
      reject(new Error("The upload timed out. Its outcome may be pending."));
    request.onload = () => {
      if (request.status === 201 && request.response)
        resolve(request.response as Document);
      else
        reject(
          apiError(
            request.status,
            request.getResponseHeader("X-Request-ID"),
            request.response,
          ),
        );
    };
    const data = new FormData();
    data.set(
      "file",
      file.type ? file : file.slice(0, file.size, "application/pdf"),
      file.name,
    );
    request.send(data);
  });
}

export function uploadMessage(error: unknown) {
  if (error instanceof ApiHttpError && error.code === "duplicate_document")
    return "This PDF is already in this workspace.";
  if (error instanceof ApiHttpError && error.status === 401)
    return "Sign in to continue the upload.";
  return error instanceof Error
    ? error.message
    : "The upload failed. Try again.";
}
