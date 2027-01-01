import { apiError, type JsonValue } from "@/lib/api-client";

export type Citation = {
  evidence_id: string;
  message_id: string;
  document_id: string;
  document_name: string;
  page_start: number | null;
  page_end: number | null;
  section_path: string[];
  mapping_quality: string;
  text: string;
};

export type VerificationMode = "disabled" | "strict";

export const verificationLabels = {
  supported: "Supported by retrieved evidence",
  partially_supported: "Partially supported",
  conflicting_evidence: "Conflicting evidence",
  insufficient_evidence: "Insufficient evidence",
  not_verified: "Not independently verified",
  verification_unavailable: "Verification unavailable",
} as const;

export type VerificationSummary = {
  mode: VerificationMode;
  status: keyof typeof verificationLabels;
  claim_count?: number;
  supported_count?: number;
  unsupported_count?: number;
  conflicting_count?: number;
  duration_ms?: number;
};

export type EvidenceTarget = Pick<
  Citation,
  "message_id" | "evidence_id" | "document_id"
> & { verificationRun?: string };

export type VerificationTrace = {
  summary: VerificationSummary;
  message_id: string;
  configuration: { model: string; revision: string };
  claims: {
    id: string;
    text: string;
    status:
      | "supported"
      | "contradicted"
      | "insufficient"
      | "conflicting"
      | "verification_error";
    reasons: string[];
    supporting_evidence_ids: string[];
    contradicting_evidence_ids: string[];
  }[];
  evidence: Record<
    string,
    Pick<Citation, "document_id" | "document_name" | "page_start" | "page_end">
  >;
};

export type Turn = {
  run_id: string;
  request_id: string;
  status: string;
  question: string;
  failure_message: string | null;
  answer: {
    text: string;
    status: string;
    limitations: string[];
    citations: Citation[];
    verification?: VerificationSummary;
  } | null;
};

export const retrievalProfiles = {
  semantic: "Semantic search",
  lexical: "Keyword search",
  hybrid: "Hybrid search",
  hybrid_reranked: "Hybrid + reranking",
} as const;

export type RetrievalProfile = keyof typeof retrievalProfiles;

export type Trace = {
  configuration: {
    mode: string;
    strategy: string;
    top_k: number;
    embedding_profile_id: string;
    pipeline?: { strategy: RetrievalProfile };
  };
  scope: { type: string; document_ids: string[] };
  metrics: {
    actual_mode?: string;
    requested_strategy?: RetrievalProfile;
    actual_strategy?: RetrievalProfile | null;
    fallback_reason?: string;
    total_ms?: number;
    candidate_count?: number;
    context_count?: number;
    context_token_estimate?: number;
    input_tokens?: number;
    output_tokens?: number;
    eligible_documents?: number;
    excluded_documents?: number;
    semantic_candidate_count?: number;
    lexical_candidate_count?: number;
    candidate_overlap?: number;
    fused_candidate_count?: number;
    reranked_candidate_count?: number;
    reranker_pair_count?: number;
    retrieval_total_ms?: number;
    query_embedding_ms?: number;
    semantic_retrieval_ms?: number;
    lexical_query_ms?: number;
    lexical_retrieval_ms?: number;
    rank_fusion_ms?: number;
    reranking_ms?: number;
    reranker_model_load_ms?: number;
    reranker_inference_ms?: number;
    context_ms?: number;
    generation_ms?: number;
    failure_component?: string;
  };
  llm: { model: string } | null;
  embedding?: { model: string; revision: string };
  reranker?: { model: string; revision: string } | null;
  candidates: {
    rank: number;
    document_name: string;
    cosine_similarity: number | null;
    semantic_rank?: number | null;
    lexical_rank?: number | null;
    lexical_score?: number | null;
    fusion_rank?: number | null;
    fusion_score?: number | null;
    reranker_rank?: number | null;
    reranker_score?: number | null;
    reranker_window_count?: number | null;
    final_rank?: number | null;
    evidence_id: string | null;
    exclusion_reason: string | null;
    cited: boolean;
  }[];
};

export async function streamQuestion(
  path: string,
  body: JsonValue,
  signal: AbortSignal,
  receive: (event: string, value: unknown) => void,
) {
  const response = await fetch(`/api/verity${path}`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "text/event-stream",
    },
    body: JSON.stringify(body),
    signal,
    cache: "no-store",
    redirect: "error",
  });
  if (!response.ok || !response.body) {
    throw apiError(
      response.status,
      response.headers.get("X-Request-ID"),
      await response.json().catch(() => null),
    );
  }
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  let terminal = false;
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += value;
      if (buffer.length > 512_000)
        throw new Error("The research response was too large.");
      let boundary = buffer.indexOf("\n\n");
      while (boundary >= 0) {
        const fields = buffer.slice(0, boundary).split("\n");
        buffer = buffer.slice(boundary + 2);
        boundary = buffer.indexOf("\n\n");
        const name = fields
          .find((line) => line.startsWith("event: "))
          ?.slice(7);
        const data = fields.find((line) => line.startsWith("data: "))?.slice(6);
        if (!name || !data) continue;
        receive(name, JSON.parse(data));
        terminal ||= [
          "response_completed",
          "request_failed",
          "request_replayed",
        ].includes(name);
      }
    }
    if (!terminal)
      throw new Error(
        "Research connection ended before completion. Check the conversation for updates.",
      );
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}
