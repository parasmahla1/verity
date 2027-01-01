"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState, type FormEvent } from "react";

import { ProcessingDetails } from "@/components/documents/processing";
import { PdfViewer } from "@/components/pdf/viewer";
import { DocumentUploads } from "@/components/documents/uploads";
import {
  Button,
  Feedback,
  field,
  primary,
} from "@/components/workspaces/forms";
import { WorkspaceResource } from "@/components/workspaces/workspace";
import {
  canManageDocuments,
  documentKeys,
  formatSize,
  ingestionActive,
  ingestionLabel,
  INGESTION_POLL_MS,
  storageLabels,
  type Document,
  type DocumentPage,
  type UploadConfig,
} from "@/lib/documents";
import { workspaceApi, type Workspace } from "@/lib/workspaces";

type DocumentAction = { kind: "rename" | "delete"; document: Document };

export function DocumentLibrary({
  workspaceId,
  upload,
}: {
  workspaceId: string;
  upload: UploadConfig;
}) {
  return (
    <WorkspaceResource id={workspaceId}>
      {(workspace, user) => (
        <Library
          key={`${user}:${workspace.id}`}
          workspace={workspace}
          user={user}
          upload={upload}
        />
      )}
    </WorkspaceResource>
  );
}

function Library({
  workspace,
  user,
  upload,
}: {
  workspace: Workspace;
  user: string;
  upload: UploadConfig;
}) {
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState("");
  const [page, setPage] = useState(1);
  const [action, setAction] = useState<DocumentAction | null>(null);
  const [downloadError, setDownloadError] = useState<Error | null>(null);
  const [downloading, setDownloading] = useState<string | null>(null);
  const [details, setDetails] = useState<Document | null>(null);
  const [preview, setPreview] = useState<Document | null>(null);
  const previewDialog = useRef<HTMLDialogElement>(null);
  const detailsDialog = useRef<HTMLDialogElement>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  const cache = useQueryClient();
  const keys = documentKeys(user, workspace.id);
  const path = `/workspaces/${workspace.id}/documents` as const;
  const canManage = canManageDocuments(workspace.role);
  const params = new URLSearchParams({ page: String(page) });
  if (query) params.set("q", query);
  if (status) params.set("storage_status", status);

  const documents = useQuery<DocumentPage>({
    queryKey: keys.list(query, page, status),
    refetchInterval: (result) =>
      result.state.data?.items.some((item) =>
        ingestionActive(item.ingestion_status),
      )
        ? INGESTION_POLL_MS
        : false,
    queryFn: ({ signal }) =>
      workspaceApi<DocumentPage>(`${path}?${params}`, { signal }),
  });

  function refresh() {
    return cache.invalidateQueries({ queryKey: keys.root });
  }

  const change = useMutation({
    mutationFn: async ({
      action,
      name,
    }: {
      action: DocumentAction;
      name: string;
    }) => {
      const target = `${path}/${action.document.id}` as const;
      if (action.kind === "rename")
        return workspaceApi<Document>(target, {
          method: "PATCH",
          body: { name },
        });
      await workspaceApi<void>(target, { method: "DELETE" });
    },
    onSuccess: (updated, { action }) => {
      if (updated) cache.setQueryData(keys.item(updated.id), updated);
      else
        cache.removeQueries({
          queryKey: keys.item(action.document.id),
          exact: true,
        });
      dialog.current?.close();
      setAction(null);
    },
    onSettled: () => refresh(),
  });

  function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    setQuery(String(data.get("query") ?? "").trim());
    setStatus(String(data.get("status") ?? ""));
    setPage(1);
  }

  function open(next: DocumentAction) {
    change.reset();
    setAction(next);
    dialog.current?.showModal();
  }

  async function download(document: Document) {
    setDownloadError(null);
    setDownloading(document.id);
    const href = `/api/verity${path}/${document.id}/download`;
    try {
      const response = await fetch(href, { method: "HEAD", cache: "no-store" });
      if (!response.ok)
        throw new Error(
          response.status === 401
            ? "Sign in to download this PDF."
            : "This PDF is unavailable for download.",
        );
      const link = window.document.createElement("a");
      link.href = href;
      link.download = document.original_filename;
      link.click();
    } catch (error) {
      setDownloadError(
        error instanceof Error
          ? error
          : new Error("The download could not start."),
      );
    } finally {
      setDownloading(null);
    }
  }

  return (
    <div className="space-y-6">
      <h1 className="font-serif text-4xl tracking-tight sm:text-5xl">
        Documents
      </h1>
      {canManage && (
        <DocumentUploads
          workspaceId={workspace.id}
          config={upload}
          refresh={refresh}
        />
      )}
      <form
        className="flex flex-wrap items-end gap-3"
        role="search"
        onSubmit={search}
      >
        <label className="flex min-w-48 flex-1 flex-col gap-1 text-sm">
          <span>Document name</span>
          <input name="query" type="search" maxLength={255} className={field} />
        </label>
        <label className="flex min-w-36 flex-col gap-1 text-sm">
          <span>Storage status</span>
          <select name="status" className={field}>
            <option value="">All statuses</option>
            {Object.entries(storageLabels).map(([value, label]) => (
              <option value={value} key={value}>
                {label}
              </option>
            ))}
          </select>
        </label>
        <Button>Search</Button>
      </form>

      <Feedback error={downloadError} />
      {documents.isPending && <p role="status">Loading documents…</p>}
      <Feedback error={documents.error} />
      {documents.isError && (
        <Button onClick={() => void documents.refetch()}>Retry</Button>
      )}
      {documents.isSuccess && documents.data.items.length === 0 && (
        <p className="rounded-md border p-4 text-sm text-muted-foreground">
          {query || status || page > 1
            ? "No documents match these filters."
            : "No documents have been added yet."}
        </p>
      )}
      <ul aria-label="Workspace documents" className="divide-y">
        {documents.data?.items.map((document) => (
          <li
            key={document.id}
            className="flex flex-wrap items-center justify-between gap-4 py-4"
          >
            <div className="min-w-0 flex-1">
              <p className="break-words font-medium">{document.name}</p>
              <p className="mt-1 text-sm text-muted-foreground">
                PDF · {formatSize(document.size_bytes)}
                {document.uploaded_at &&
                  ` · ${new Date(document.uploaded_at).toLocaleDateString()}`}
              </p>
              <p className="text-sm text-muted-foreground">
                {storageLabels[document.storage_status]}
                {document.storage_status === "uploaded" &&
                  ` · ${ingestionLabel(document.ingestion_status, document.ingestion_failure_code)}`}
              </p>
            </div>
            <div className="flex flex-wrap gap-2">
              {document.storage_status === "uploaded" && (
                <Button
                  aria-label={`Processing details for ${document.name}`}
                  onClick={() => {
                    setDetails(document);
                    detailsDialog.current?.showModal();
                  }}
                >
                  Processing details
                </Button>
              )}
              {document.storage_status === "uploaded" && (
                <Button
                  aria-label={`Preview ${document.name}`}
                  onClick={() => {
                    setPreview(document);
                    previewDialog.current?.showModal();
                  }}
                >
                  Preview
                </Button>
              )}
              {document.storage_status === "uploaded" && (
                <Button
                  aria-label={`Download ${document.name}`}
                  disabled={downloading !== null}
                  onClick={() => void download(document)}
                >
                  {downloading === document.id ? "Checking…" : "Download"}
                </Button>
              )}
              {canManage && document.storage_status === "uploaded" && (
                <Button
                  aria-label={`Rename ${document.name}`}
                  onClick={() => open({ kind: "rename", document })}
                >
                  Rename
                </Button>
              )}
              {canManage && document.storage_status !== "uploading" && (
                <Button
                  aria-label={`Delete ${document.name}`}
                  disabled={document.ingestion_status === "processing"}
                  onClick={() => open({ kind: "delete", document })}
                >
                  {document.storage_status === "delete_failed" ||
                  document.storage_status === "deleting"
                    ? "Retry deletion"
                    : "Delete"}
                </Button>
              )}
            </div>
          </li>
        ))}
      </ul>
      {(page > 1 || documents.data?.has_more) && (
        <nav
          aria-label="Document pages"
          className="flex items-center gap-3 text-sm"
        >
          <Button
            disabled={page === 1 || documents.isFetching}
            onClick={() => setPage(page - 1)}
          >
            Previous
          </Button>
          <span>Page {page}</span>
          <Button
            disabled={
              !documents.data?.has_more ||
              documents.isFetching ||
              page === 10000
            }
            onClick={() => setPage(page + 1)}
          >
            Next
          </Button>
        </nav>
      )}

      <dialog
        ref={dialog}
        aria-labelledby="document-action-title"
        onCancel={(event) => {
          if (change.isPending) event.preventDefault();
        }}
        className="m-auto w-[min(30rem,calc(100%-2rem))] rounded-lg border bg-card p-5 text-card-foreground backdrop:bg-black/40"
      >
        {action && (
          <form
            className="space-y-4"
            key={`${action.kind}:${action.document.id}`}
            onSubmit={(event) => {
              event.preventDefault();
              const name = String(
                new FormData(event.currentTarget).get("name") ?? "",
              ).trim();
              change.mutate({ action, name });
            }}
          >
            <h2 id="document-action-title" className="text-lg font-semibold">
              {action.kind === "rename" ? "Rename document" : "Delete document"}
            </h2>
            {action.kind === "rename" ? (
              <label className="block space-y-1 text-sm">
                <span>New name</span>
                <input
                  name="name"
                  required
                  maxLength={255}
                  defaultValue={action.document.name}
                  className={field}
                />
              </label>
            ) : (
              <p className="break-words text-sm">
                Permanently delete <strong>{action.document.name}</strong> and
                its stored PDF?
              </p>
            )}
            <Feedback error={change.error} />
            <div className="flex justify-end gap-2">
              <Button
                type="button"
                disabled={change.isPending}
                onClick={() => dialog.current?.close()}
              >
                Cancel
              </Button>
              <Button className={primary} disabled={change.isPending}>
                {action.kind === "rename" ? "Save name" : "Confirm deletion"}
              </Button>
            </div>
          </form>
        )}
      </dialog>
      <dialog
        ref={previewDialog}
        onClose={() => setPreview(null)}
        aria-label="Document preview"
        className="m-auto max-h-[92dvh] w-[min(72rem,calc(100%-1rem))] overflow-auto rounded-lg border bg-card text-card-foreground backdrop:bg-black/40"
      >
        {preview && (
          <PdfViewer
            title={preview.name}
            contentUrl={`/api/verity${path}/${preview.id}/content`}
            downloadUrl={`/api/verity${path}/${preview.id}/download`}
            close={() => previewDialog.current?.close()}
          />
        )}
      </dialog>
      <dialog
        ref={detailsDialog}
        onClose={() => setDetails(null)}
        aria-labelledby="processing-heading"
        className="m-auto max-h-[85dvh] w-[min(42rem,calc(100%-2rem))] overflow-auto rounded-lg border bg-card p-5 text-card-foreground backdrop:bg-black/40"
      >
        {details && (
          <ProcessingDetails
            key={`${user}:${workspace.id}:${details.id}`}
            workspaceId={workspace.id}
            document={details}
            user={user}
            canManage={canManage}
            close={() => detailsDialog.current?.close()}
          />
        )}
      </dialog>
    </div>
  );
}
