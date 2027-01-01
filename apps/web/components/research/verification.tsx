"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { Button } from "@/components/workspaces/forms";
import {
  verificationLabels,
  type EvidenceTarget,
  type VerificationSummary,
  type VerificationTrace,
} from "@/lib/research";
import { workspaceApi } from "@/lib/workspaces";

const outcomes = {
  supported: "Supported",
  contradicted: "Contradicted",
  insufficient: "Insufficient support",
  conflicting: "Conflicting evidence",
  verification_error: "Assessment unavailable",
};

export function AnswerVerification({
  root,
  path,
  conversation,
  run,
  summary,
  openEvidence,
}: {
  root: readonly unknown[];
  path: `/workspaces/${string}`;
  conversation: string;
  run: string;
  summary?: VerificationSummary;
  openEvidence: (source: EvidenceTarget) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const strict = summary?.mode === "strict";
  const query = useQuery<VerificationTrace>({
    queryKey: [...root, conversation, "verification", run],
    queryFn: ({ signal }) =>
      workspaceApi(`${path}/retrieval-runs/${run}/verification`, { signal }),
    enabled: !!strict && expanded,
    gcTime: 0,
    retry: false,
    refetchInterval: expanded ? 15_000 : false,
  });
  const data = query.isError ? undefined : query.data;
  if (!strict) {
    return (
      <p className="text-sm text-muted-foreground">
        {verificationLabels.not_verified}
      </p>
    );
  }
  return (
    <details
      className="space-y-2 rounded-md border p-2 text-sm"
      onToggle={(event) => setExpanded(event.currentTarget.open)}
    >
      <summary className="cursor-pointer">
        {verificationLabels[summary.status]} · Claim assessments
      </summary>
      <p>
        {summary.claim_count ?? 0} assessed · {summary.supported_count ?? 0}{" "}
        supported · {summary.unsupported_count ?? 0} omitted or qualified ·{" "}
        {summary.conflicting_count ?? 0} conflicting
        {summary.duration_ms != null &&
          ` · ${(summary.duration_ms / 1000).toFixed(2)} s`}
      </p>
      {expanded && query.isPending && <p role="status">Loading assessments…</p>}
      {query.isError && <p role="alert">These assessments are unavailable.</p>}
      {data && (
        <div className="space-y-3">
          <p className="break-words text-muted-foreground">
            {data.configuration.model} ·{" "}
            {data.configuration.revision.slice(0, 12)}
          </p>
          {data.claims.length > 0 && (
            <p className="font-medium">
              Technical inspection includes draft claims omitted from the
              answer.
            </p>
          )}
          {data.claims.map((claim) => (
            <section key={claim.id} className="space-y-1 border-t pt-2">
              <p className="font-medium">{outcomes[claim.status]}</p>
              <p className="break-words">{claim.text}</p>
              {(
                [
                  ["Support", claim.supporting_evidence_ids],
                  ["Contradiction", claim.contradicting_evidence_ids],
                ] as const
              ).map(([label, identities]) =>
                identities.map((identity) => {
                  const item = data.evidence[identity];
                  if (!item) return null;
                  return (
                    <Button
                      key={`${label}-${identity}`}
                      type="button"
                      onClick={() =>
                        openEvidence({
                          message_id: data.message_id,
                          evidence_id: identity,
                          document_id: item.document_id,
                          verificationRun: run,
                        })
                      }
                    >
                      {label} [{identity}] · {item.document_name}
                      {item.page_start && ` · p. ${item.page_start}`}
                    </Button>
                  );
                }),
              )}
            </section>
          ))}
        </div>
      )}
    </details>
  );
}
