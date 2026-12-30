"use client";

import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { Button, Feedback } from "@/components/workspaces/forms";
import { ApiHttpError } from "@/lib/api-client";
import { documentKeys, INGESTION_POLL_MS } from "@/lib/documents";
import { workspaceApi } from "@/lib/workspaces";

type Status =
  "missing" | "pending" | "processing" | "retry_wait" | "completed" | "failed";
type ChunkSet = {
  id: string | null;
  strategy: "fixed" | "structure";
  status: Status;
  chunk_count: number;
  average_token_count: number;
  max_token_count: number;
  failure_message: string | null;
};
type Chunking = { parsed_document_id: string | null; strategies: ChunkSet[] };
type ChunkPage = {
  parsed_document_id: string;
  total: number;
  page_size: number;
  items: {
    id: string;
    ordinal: number;
    text: string;
    token_count: number;
    page_numbers: number[];
    section_path: string[];
    mapping_quality: "exact" | "approximate" | "unavailable";
  }[];
};
type Props = {
  user: string;
  workspaceId: string;
  documentId: string;
  parsedId: string;
  canManage: boolean;
};

const names = { fixed: "Fixed-size", structure: "Structure-aware" };
const labels: Record<Status, string> = {
  missing: "Awaiting generation",
  pending: "Queued",
  processing: "Generating",
  retry_wait: "Retry scheduled",
  completed: "Completed",
  failed: "Generation failed",
};
const active = (status: Status) =>
  status === "pending" || status === "processing" || status === "retry_wait";

export function ChunkingPanel({
  user,
  workspaceId,
  documentId,
  parsedId,
  canManage,
}: Props) {
  const cache = useQueryClient();
  const keys = documentKeys(user, workspaceId);
  const key = [...keys.item(documentId), "chunking", parsedId] as const;
  const path = `/workspaces/${workspaceId}/documents/${documentId}` as const;
  const status = useQuery<Chunking>({
    queryKey: key,
    queryFn: ({ signal }) =>
      workspaceApi<Chunking>(`${path}/chunking`, { signal }),
    refetchInterval: (query) =>
      query.state.data?.strategies.some((set) => active(set.status))
        ? INGESTION_POLL_MS
        : false,
  });
  const request = useMutation({
    mutationFn: () =>
      workspaceApi<Chunking>(`${path}/chunking/reprocess`, { method: "POST" }),
    onSuccess: (result) => cache.setQueryData(key, result),
    onSettled: () => cache.invalidateQueries({ queryKey: keys.root }),
  });
  const [selectedId, select] = useState("");
  const responseId = status.data?.parsed_document_id;
  useEffect(() => {
    if (responseId !== undefined && responseId !== parsedId) {
      void cache.invalidateQueries({
        queryKey: documentKeys(user, workspaceId).ingestion(documentId),
      });
    }
  }, [cache, documentId, parsedId, responseId, user, workspaceId]);

  const strategies =
    responseId === parsedId ? (status.data?.strategies ?? []) : [];
  const complete = strategies.filter(
    (set) => set.status === "completed" && set.id,
  );
  const selected = complete.find((set) => set.id === selectedId);
  const canRetry =
    canManage &&
    strategies.some(
      (set) => set.status === "missing" || set.status === "failed",
    );

  return (
    <section
      className="space-y-3 border-t pt-3"
      aria-labelledby="chunking-heading"
    >
      <h3 id="chunking-heading" className="font-medium">
        Chunk generation
      </h3>
      {status.isPending && <p role="status">Loading chunk status…</p>}
      <Feedback error={status.error} />
      {status.isError && (
        <Button onClick={() => void status.refetch()}>
          Retry loading chunk status
        </Button>
      )}
      <ul className="space-y-2 text-sm">
        {strategies.map((set) => (
          <li key={set.strategy}>
            <span className="font-medium">{names[set.strategy]}</span>{" "}
            <span role="status">{labels[set.status]}</span>
            {set.status === "completed" && (
              <p>
                {set.chunk_count} chunks · {set.average_token_count} average
                tokens · {set.max_token_count} max tokens
              </p>
            )}
            {set.failure_message && (
              <p className="text-muted-foreground">{set.failure_message}</p>
            )}
          </li>
        ))}
      </ul>
      {canRetry && (
        <Button disabled={request.isPending} onClick={() => request.mutate()}>
          {request.isPending ? "Queuing chunks…" : "Retry chunk generation"}
        </Button>
      )}
      <Feedback error={request.error} />
      {complete.length > 0 && (
        <label className="flex flex-wrap items-center gap-2 text-sm">
          Inspect chunks
          <select
            className="rounded-md border bg-background px-2 py-1"
            value={selected?.id ?? ""}
            onChange={(event) => select(event.target.value)}
          >
            <option value="">Choose a strategy</option>
            {complete.map((set) => (
              <option key={set.id} value={set.id ?? ""}>
                {names[set.strategy]}
              </option>
            ))}
          </select>
        </label>
      )}
      {selected?.id && (
        <ChunkInspector
          key={selected.id}
          path={path}
          parsedId={parsedId}
          setId={selected.id}
          queryKey={key}
          refresh={() => void cache.invalidateQueries({ queryKey: keys.root })}
        />
      )}
    </section>
  );
}

function ChunkInspector({
  path,
  parsedId,
  setId,
  queryKey,
  refresh,
}: {
  path: `/workspaces/${string}/documents/${string}`;
  parsedId: string;
  setId: string;
  queryKey: readonly unknown[];
  refresh: () => void;
}) {
  const [page, setPage] = useState(1);
  const result = useQuery<ChunkPage>({
    queryKey: [...queryKey, setId, page],
    queryFn: ({ signal }) =>
      workspaceApi<ChunkPage>(
        `${path}/chunk-sets/${setId}/chunks?page=${page}&page_size=5`,
        { signal },
      ),
  });
  const data =
    !result.isError && result.data?.parsed_document_id === parsedId
      ? result.data
      : undefined;
  return (
    <div className="space-y-3" aria-label="Chunk inspector">
      {result.isPending && <p role="status">Loading chunks…</p>}
      <Feedback error={result.error} />
      {result.error instanceof ApiHttpError && result.error.status === 404 && (
        <Button onClick={refresh}>Refresh processing details</Button>
      )}
      {data?.items.map((chunk) => (
        <article
          key={chunk.id}
          className="space-y-1 rounded-md border p-3 text-sm"
        >
          <h4 className="font-medium">
            Chunk {chunk.ordinal} · {chunk.token_count} tokens
          </h4>
          {chunk.page_numbers.length > 0 && (
            <p>
              {chunk.page_numbers.length === 1 ? "Page" : "Pages"}{" "}
              {chunk.page_numbers.join(", ")}
            </p>
          )}
          {chunk.section_path.length > 0 && (
            <p className="break-words">{chunk.section_path.join(" / ")}</p>
          )}
          <p className="text-muted-foreground">
            Source mapping {chunk.mapping_quality}
          </p>
          <p className="max-h-56 overflow-auto whitespace-pre-wrap break-words">
            {chunk.text}
          </p>
        </article>
      ))}
      {data && (
        <div className="flex items-center justify-between gap-2 text-sm">
          <Button disabled={page === 1} onClick={() => setPage(page - 1)}>
            Previous page
          </Button>
          <span>
            Page {page} of {Math.ceil(data.total / data.page_size)}
          </span>
          <Button
            disabled={page * data.page_size >= data.total}
            onClick={() => setPage(page + 1)}
          >
            Next page
          </Button>
        </div>
      )}
    </div>
  );
}
