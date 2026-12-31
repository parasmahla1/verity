"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { Button, Feedback } from "@/components/workspaces/forms";
import { type Trace } from "@/lib/research";
import { workspaceApi } from "@/lib/workspaces";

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
                  {trace.metrics.actual_mode ?? trace.configuration.mode}
                  {trace.metrics.fallback_reason &&
                    ` (fallback: ${trace.metrics.fallback_reason})`}
                </dd>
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
                  {trace.metrics.eligible_documents ?? 0} /{" "}
                  {trace.metrics.excluded_documents ?? 0}
                </dd>
                <dt>Retrieved / context</dt>
                <dd>
                  {trace.metrics.candidate_count ?? 0} /{" "}
                  {trace.metrics.context_count ?? 0}
                </dd>
                <dt>Duration</dt>
                <dd>
                  {trace.metrics.total_ms === undefined
                    ? "Unavailable"
                    : `${trace.metrics.total_ms} ms`}
                </dd>
                <dt>Embedding model</dt>
                <dd>{trace.embedding?.model ?? "Unavailable"}</dd>
                <dt>Generation model</dt>
                <dd>{trace.llm?.model ?? "None"}</dd>
                <dt>Provider tokens</dt>
                <dd>
                  {trace.metrics.input_tokens ?? "Unavailable"} input ·{" "}
                  {trace.metrics.output_tokens ?? "Unavailable"} output
                </dd>
              </dl>
              {trace.candidates.length > 0 && (
                <ol className="divide-y">
                  {trace.candidates.map((item) => (
                    <li key={item.rank} className="py-2">
                      <span className="font-medium">
                        {item.rank}. {item.document_name}
                      </span>{" "}
                      · cosine similarity {item.cosine_similarity.toFixed(3)} ·{" "}
                      {item.cited
                        ? "Cited"
                        : item.evidence_id
                          ? "Provided to Gemini"
                          : item.exclusion_reason?.replaceAll("_", " ")}
                    </li>
                  ))}
                </ol>
              )}
            </>
          )}
        </section>
      )}
    </div>
  );
}
