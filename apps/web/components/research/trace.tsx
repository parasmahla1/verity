"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { Button, Feedback } from "@/components/workspaces/forms";
import { retrievalProfiles, type Trace } from "@/lib/research";
import { workspaceApi } from "@/lib/workspaces";

const timingFields = {
  query_embedding_ms: "Query embedding",
  semantic_retrieval_ms: "Semantic query",
  lexical_query_ms: "Keyword query construction",
  lexical_retrieval_ms: "Keyword query",
  rank_fusion_ms: "Rank fusion",
  reranker_model_load_ms: "Reranker load",
  reranker_inference_ms: "Reranker inference",
  reranking_ms: "Reranking wall time",
  retrieval_total_ms: "Retrieval wall time",
  context_ms: "Evidence context",
  generation_ms: "Generation",
  total_ms: "Request wall time",
} as const;

export function RetrievalTrace({
  root,
  path,
  run,
}: {
  root: readonly unknown[];
  path: `/workspaces/${string}`;
  run: string;
}) {
  const [open, setOpen] = useState(false);
  const data = useQuery<Trace>({
    queryKey: [...root, "trace", run],
    enabled: open,
    queryFn: ({ signal }) =>
      workspaceApi(`${path}/retrieval-runs/${run}`, { signal }),
  });
  const trace = data.data;
  const requested =
    trace?.metrics.requested_strategy ??
    trace?.configuration.pipeline?.strategy ??
    "semantic";
  return (
    <div className="space-y-2 text-sm">
      <Button onClick={() => setOpen(!open)} aria-expanded={open}>
        {open ? "Hide retrieval trace" : "Show retrieval trace"}
      </Button>
      {open && (
        <section
          className="space-y-2 rounded-md border p-3"
          aria-label="Retrieval trace"
        >
          <Feedback error={data.error} />
          {data.isPending && <p role="status">Loading retrieval trace…</p>}
          {trace && (
            <>
              <dl className="grid grid-cols-[auto_1fr] gap-x-4">
                <dt>Retrieval</dt>
                <dd>
                  {retrievalProfiles[requested]}
                  {trace.metrics.actual_strategy &&
                    trace.metrics.actual_strategy !== requested &&
                    ` · Executed ${retrievalProfiles[trace.metrics.actual_strategy]}`}
                  {trace.metrics.failure_component &&
                    ` · Failed stage ${trace.metrics.failure_component}`}
                </dd>
                {requested !== "lexical" && (
                  <>
                    <dt>Vector search</dt>
                    <dd>
                      {trace.metrics.actual_mode ?? "Unavailable"}
                      {trace.metrics.fallback_reason &&
                        ` (requested ${trace.configuration.mode}, fallback ${trace.metrics.fallback_reason})`}
                    </dd>
                  </>
                )}
                <dt>Strategy</dt>
                <dd>
                  {trace.configuration.strategy === "fixed"
                    ? "Fixed-size"
                    : "Structure-aware"}
                </dd>
                <dt>Scope</dt>
                <dd>
                  {trace.scope.type === "workspace"
                    ? "Workspace"
                    : `${trace.scope.document_ids.length} selected documents`}
                </dd>
                <dt>Eligible / excluded</dt>
                <dd>
                  {trace.metrics.eligible_documents ?? "—"} /{" "}
                  {trace.metrics.excluded_documents ?? "—"}
                </dd>
                <dt>Retrieved / context</dt>
                <dd>
                  {trace.metrics.candidate_count ?? "—"} /{" "}
                  {trace.metrics.context_count ?? "—"}
                </dd>
                <dt>Semantic / keyword / overlap</dt>
                <dd>
                  {trace.metrics.semantic_candidate_count ?? "—"} /{" "}
                  {trace.metrics.lexical_candidate_count ?? "—"} /{" "}
                  {trace.metrics.candidate_overlap ?? "—"}
                </dd>
                <dt>Fused / reranked</dt>
                <dd>
                  {trace.metrics.fused_candidate_count ?? "—"} /{" "}
                  {trace.metrics.reranked_candidate_count ?? "—"}
                </dd>
                {requested !== "lexical" && (
                  <>
                    <dt>Embedding model</dt>
                    <dd>{trace.embedding?.model ?? "Unavailable"}</dd>
                  </>
                )}
                {trace.reranker && (
                  <>
                    <dt>Reranker</dt>
                    <dd>
                      {trace.reranker.model} ·{" "}
                      {trace.reranker.revision.slice(0, 12)}
                    </dd>
                    <dt>Reranker pairs</dt>
                    <dd>{trace.metrics.reranker_pair_count ?? "—"}</dd>
                  </>
                )}
                <dt>Generation model</dt>
                <dd>{trace.llm?.model ?? "None"}</dd>
                <dt>Provider tokens</dt>
                <dd>
                  {trace.metrics.input_tokens ?? "Unavailable"} input ·{" "}
                  {trace.metrics.output_tokens ?? "Unavailable"} output
                </dd>
              </dl>
              <dl className="grid grid-cols-[auto_1fr] gap-x-4">
                {(
                  Object.keys(timingFields) as (keyof typeof timingFields)[]
                ).map((field) => {
                  const time = trace.metrics[field];
                  return time == null ? null : (
                    <div key={field} className="contents">
                      <dt>{timingFields[field]}</dt>
                      <dd>{time} ms</dd>
                    </div>
                  );
                })}
              </dl>
              {trace.candidates.length > 0 && (
                <ol className="divide-y">
                  {trace.candidates.map((item) => (
                    <li key={item.rank} className="py-2">
                      <span className="font-medium">
                        {item.rank}. {item.document_name}
                      </span>{" "}
                      ·{" "}
                      {item.cited
                        ? "Cited"
                        : item.evidence_id
                          ? "Provided to Gemini"
                          : item.exclusion_reason?.replaceAll("_", " ")}
                      <div className="mt-1 flex flex-wrap gap-x-3 text-xs text-muted-foreground">
                        <span>
                          Semantic #{item.semantic_rank ?? "—"} · cosine{" "}
                          {item.cosine_similarity?.toFixed(3) ?? "—"}
                        </span>
                        <span>
                          Keyword #{item.lexical_rank ?? "—"} · rank score{" "}
                          {item.lexical_score?.toFixed(3) ?? "—"}
                        </span>
                        <span>
                          Fusion #{item.fusion_rank ?? "—"} · RRF{" "}
                          {item.fusion_score?.toFixed(4) ?? "—"}
                        </span>
                        <span>
                          Reranker #{item.reranker_rank ?? "—"} · logit{" "}
                          {item.reranker_score?.toFixed(3) ?? "—"}
                        </span>
                        <span>Final #{item.final_rank ?? "—"}</span>
                        {item.reranker_window_count != null && (
                          <span>
                            {item.reranker_window_count} passage{" "}
                            {item.reranker_window_count === 1
                              ? "window"
                              : "windows"}
                          </span>
                        )}
                      </div>
                    </li>
                  ))}
                </ol>
              )}
              {trace.candidates.length > 0 && (
                <p className="text-xs text-muted-foreground">
                  These scores describe retrieval relevance.
                </p>
              )}
            </>
          )}
        </section>
      )}
    </div>
  );
}
