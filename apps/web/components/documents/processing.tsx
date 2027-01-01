"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { IndexingPanel } from "@/components/documents/indexing";
import { ChunkingPanel } from "@/components/documents/chunking";
import { Button, Feedback, primary } from "@/components/workspaces/forms";
import {
  documentKeys,
  ingestionActive,
  ingestionLabel,
  INGESTION_POLL_MS,
  type Document,
  type IngestionDetails,
} from "@/lib/documents";
import { workspaceApi } from "@/lib/workspaces";

export function ProcessingDetails({
  workspaceId,
  document,
  user,
  canManage,
  close,
}: {
  workspaceId: string;
  document: Document;
  user: string;
  canManage: boolean;
  close: () => void;
}) {
  const cache = useQueryClient();
  const keys = documentKeys(user, workspaceId);
  const path = `/workspaces/${workspaceId}/documents/${document.id}` as const;
  const details = useQuery<IngestionDetails>({
    queryKey: keys.ingestion(document.id),
    queryFn: ({ signal }) =>
      workspaceApi<IngestionDetails>(`${path}/ingestion`, { signal }),
    refetchInterval: (query) =>
      query.state.data && ingestionActive(query.state.data.ingestion_status)
        ? INGESTION_POLL_MS
        : false,
  });
  const request = useMutation({
    mutationFn: () =>
      workspaceApi<IngestionDetails>(`${path}/reprocess`, { method: "POST" }),
    onSuccess: (data) => cache.setQueryData(keys.ingestion(document.id), data),
    onSettled: () => cache.invalidateQueries({ queryKey: keys.root }),
  });

  const data = details.data;
  const job = data?.latest_job;
  const parsed = data?.parsed;

  return (
    <section className="space-y-4">
      <h2 id="processing-heading" className="text-lg font-semibold">
        Processing details
      </h2>
      <p className="break-words">{document.name}</p>
      {details.isPending && <p role="status">Loading processing status…</p>}
      <Feedback error={details.error} />
      {details.isError && (
        <Button onClick={() => void details.refetch()}>
          Retry loading status
        </Button>
      )}
      {data && (
        <p role="status">
          {ingestionLabel(data.ingestion_status, job?.failure_code)}
        </p>
      )}
      {job && (
        <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
          <dt>Parser</dt>
          <dd>
            {job.parser_name} {job.parser_version}
          </dd>
          <dt>Attempts</dt>
          <dd>
            {job.attempt_count} of {job.max_attempts}
          </dd>
          {job.started_at && (
            <>
              <dt>Started</dt>
              <dd>{new Date(job.started_at).toLocaleString()}</dd>
            </>
          )}
          {job.completed_at && (
            <>
              <dt>Finished</dt>
              <dd>{new Date(job.completed_at).toLocaleString()}</dd>
            </>
          )}
          {data.ingestion_status === "retry_wait" && (
            <>
              <dt>Retry after</dt>
              <dd>{new Date(job.available_at).toLocaleString()}</dd>
            </>
          )}
        </dl>
      )}
      {job?.failure_message && (
        <p className="text-sm text-muted-foreground">{job.failure_message}</p>
      )}
      {parsed && (
        <div className="border-t pt-3">
          <p className="font-medium">
            {job?.id === parsed.ingestion_job_id
              ? "Parsed representation"
              : "Previous successful parse remains available"}
          </p>
          <p className="text-sm">
            {parsed.parser_name} {parsed.parser_version} · {parsed.page_count}{" "}
            pages · {parsed.element_count} elements · {parsed.character_count}{" "}
            characters
          </p>
        </div>
      )}
      {parsed?.id && (
        <ChunkingPanel
          key={`chunking:${parsed.id}`}
          parsedId={parsed.id}
          documentId={document.id}
          workspaceId={workspaceId}
          user={user}
          canManage={canManage && document.storage_status === "uploaded"}
        />
      )}
      {parsed?.id && (
        <IndexingPanel
          key={`indexing:${parsed.id}`}
          parsedId={parsed.id}
          documentId={document.id}
          workspaceId={workspaceId}
          user={user}
          canManage={canManage && document.storage_status === "uploaded"}
        />
      )}
      <Feedback error={request.error} />
      <div className="flex justify-end gap-2">
        <Button onClick={close}>Close</Button>
        {canManage && data && (
          <Button
            className={primary}
            disabled={
              request.isPending || ingestionActive(data.ingestion_status)
            }
            onClick={() => request.mutate()}
          >
            {request.isPending ? "Queuing…" : "Reprocess"}
          </Button>
        )}
      </div>
    </section>
  );
}
