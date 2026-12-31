import { apiError, type JsonValue } from "@/lib/api-client";

export type Citation = {
  evidence_id: string;
  document_name: string;
  page_start: number | null;
  page_end: number | null;
  section_path: string[];
  mapping_quality: string;
  text: string;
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
  } | null;
};

export type Trace = {
  configuration: {
    mode: string;
    strategy: string;
    top_k: number;
    embedding_profile_id: string;
  };
  scope: { type: string; document_ids: string[] };
  metrics: {
    actual_mode?: string;
    fallback_reason?: string;
    total_ms?: number;
    candidate_count?: number;
    context_count?: number;
    context_token_estimate?: number;
    input_tokens?: number;
    output_tokens?: number;
    eligible_documents?: number;
    excluded_documents?: number;
  };
  llm: { model: string } | null;
  embedding?: { model: string; revision: string };
  candidates: {
    rank: number;
    document_name: string;
    cosine_similarity: number;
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
