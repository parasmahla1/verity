"use client";

import { useQuery } from "@tanstack/react-query";

import { PdfViewer } from "@/components/pdf/viewer";
import { Button } from "@/components/workspaces/forms";
import { precisionLabels, type ResolvedCitation } from "@/lib/pdf-geometry";
import type { EvidenceTarget } from "@/lib/research";
import { workspaceApi } from "@/lib/workspaces";

export function EvidencePanel({
  root,
  path,
  conversation,
  source,
  close,
}: {
  root: readonly unknown[];
  path: `/workspaces/${string}`;
  conversation: string;
  source: EvidenceTarget;
  close: () => void;
}) {
  const query = useQuery<ResolvedCitation>({
    queryKey: [
      ...root,
      conversation,
      "citation",
      source.message_id,
      source.evidence_id,
      source.verificationRun,
    ],
    queryFn: ({ signal }) =>
      workspaceApi(
        source.verificationRun
          ? `${path}/retrieval-runs/${source.verificationRun}/verification/evidence/${source.evidence_id}`
          : `${path}/conversations/${conversation}/messages/${source.message_id}/citations/${source.evidence_id}`,
        { signal },
      ),
    gcTime: 0,
    retry: false,
    refetchInterval: 15_000,
    placeholderData: (previous) =>
      previous?.document_id === source.document_id ? previous : undefined,
  });
  const result = query.data;
  if (query.isError || !result || result.availability !== "available") {
    return (
      <aside
        aria-label="Citation evidence"
        className="space-y-2 rounded-lg border p-3"
      >
        <Button onClick={close}>Close evidence</Button>
        {query.isPending ? (
          <p role="status">Resolving citation…</p>
        ) : (
          <p role="alert">This cited source is unavailable.</p>
        )}
      </aside>
    );
  }
  const file = `/api/verity${path}/documents/${result.document_id}`;
  return (
    <aside aria-label="Citation evidence" className="min-w-0 space-y-3">
      <PdfViewer
        title={result.document_name}
        contentUrl={`${file}/content`}
        downloadUrl={`${file}/download`}
        close={close}
        target={{
          key: `${source.message_id}:${source.evidence_id}${query.isPlaceholderData ? ":loading" : ""}`,
          pages: query.isPlaceholderData ? [] : result.pages,
        }}
      />
      {query.isPlaceholderData ? (
        <p role="status">Resolving citation…</p>
      ) : (
        <div className="space-y-2 rounded-lg border p-3 text-sm">
          <p className="font-medium">
            {precisionLabels[result.precision]} · Pages{" "}
            {result.pages.map((page) => page.page_number).join(", ")}
          </p>
          {result.section_path.length > 0 && (
            <p>{result.section_path.join(" / ")}</p>
          )}
          {result.precision === "approximate_region" && (
            <p>The outlined region may include surrounding text.</p>
          )}
          {result.precision === "page_only" && (
            <p>Only the source page is available for this citation.</p>
          )}
          {(result.quote ?? result.excerpt) && (
            <blockquote className="border-l pl-2 whitespace-pre-wrap break-words">
              {result.quote ?? result.excerpt}
            </blockquote>
          )}
        </div>
      )}
    </aside>
  );
}
