"use client";

import { useEffect } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { Button, Feedback } from "@/components/workspaces/forms";
import { documentKeys, INGESTION_POLL_MS } from "@/lib/documents";
import { workspaceApi } from "@/lib/workspaces";

type State =
  | "waiting"
  | "missing"
  | "pending"
  | "processing"
  | "retry_wait"
  | "completed"
  | "failed";
type Indexing = {
  parsed_document_id: string | null;
  enabled: boolean;
  indexed: boolean;
  strategies: {
    strategy: "fixed" | "structure";
    status: State;
    chunk_status: string;
    model: string;
    revision: string;
    dimensions: number;
    expected_chunk_count: number;
    embedded_chunk_count: number;
    cache_hit_count: number;
    completed_at: string | null;
    failure_message: string | null;
  }[];
};

const labels: Record<State, string> = {
  waiting: "Waiting for compatible chunks",
  missing: "Awaiting indexing",
  pending: "Queued",
  processing: "Generating embeddings",
  retry_wait: "Retry scheduled",
  completed: "Indexed",
  failed: "Indexing failed",
};
const active = (status: string) =>
  status === "pending" || status === "processing" || status === "retry_wait";

export function IndexingPanel({
  user,
  workspaceId,
  documentId,
  parsedId,
  canManage,
}: {
  user: string;
  workspaceId: string;
  documentId: string;
  parsedId: string;
  canManage: boolean;
}) {
  const cache = useQueryClient();
  const keys = documentKeys(user, workspaceId);
  const queryKey = [...keys.item(documentId), "indexing", parsedId] as const;
  const path =
    `/workspaces/${workspaceId}/documents/${documentId}/indexing` as const;
  const result = useQuery<Indexing>({
    queryKey,
    queryFn: ({ signal }) => workspaceApi<Indexing>(path, { signal }),
    refetchInterval: ({ state }) =>
      state.data?.enabled &&
      state.data.strategies.some(
        (set) => active(set.status) || active(set.chunk_status),
      )
        ? INGESTION_POLL_MS
        : false,
  });
  const retry = useMutation({
    mutationFn: () =>
      workspaceApi<Indexing>(`${path}/reprocess`, { method: "POST" }),
    onSuccess: (data) => cache.setQueryData(queryKey, data),
    onSettled: () => cache.invalidateQueries({ queryKey: keys.root }),
  });
  const responseId = result.data?.parsed_document_id;
  useEffect(() => {
    if (responseId !== undefined && responseId !== parsedId) {
      void cache.invalidateQueries({
        queryKey: documentKeys(user, workspaceId).ingestion(documentId),
      });
    }
  }, [cache, documentId, parsedId, responseId, user, workspaceId]);
  const data = responseId === parsedId ? result.data : undefined;
  const retryAvailable = data?.strategies.some(
    (set) =>
      set.status === "failed" ||
      set.status === "missing" ||
      (set.status === "waiting" &&
        (set.chunk_status === "failed" || set.chunk_status === "missing")),
  );

  return (
    <section
      className="space-y-3 border-t pt-3"
      aria-labelledby="indexing-heading"
    >
      <h3 id="indexing-heading" className="font-medium">
        Vector indexing
      </h3>
      {result.isPending && <p role="status">Loading indexing status…</p>}
      <Feedback error={result.error} />
      {result.isError && (
        <Button onClick={() => void result.refetch()}>
          Reload indexing status
        </Button>
      )}
      {data && !data.enabled && (
        <p className="text-sm">Local indexing is disabled.</p>
      )}
      {data?.enabled && (
        <ul className="space-y-3 text-sm">
          {data.strategies.map((set) => (
            <li key={set.strategy}>
              <span className="font-medium">
                {set.strategy === "fixed"
                  ? "Fixed-size embeddings"
                  : "Structure-aware embeddings"}
              </span>{" "}
              <span role="status">
                {set.chunk_status === "failed"
                  ? "Compatible chunk generation failed"
                  : labels[set.status]}
              </span>
              <p>
                {set.model} · {set.dimensions} dimensions ·{" "}
                <code title={set.revision}>{set.revision.slice(0, 8)}</code>
              </p>
              {set.status === "completed" && (
                <p>
                  {set.embedded_chunk_count} of {set.expected_chunk_count}{" "}
                  chunks embedded · {set.cache_hit_count} cache hits
                  {set.completed_at &&
                    ` · ${new Date(set.completed_at).toLocaleString()}`}
                </p>
              )}
              {set.failure_message && (
                <p className="text-muted-foreground">{set.failure_message}</p>
              )}
            </li>
          ))}
        </ul>
      )}
      {canManage && data?.enabled && retryAvailable && (
        <Button disabled={retry.isPending} onClick={() => retry.mutate()}>
          {retry.isPending ? "Queuing indexing…" : "Retry vector indexing"}
        </Button>
      )}
      <Feedback error={retry.error} />
    </section>
  );
}
