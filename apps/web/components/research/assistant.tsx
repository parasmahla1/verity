"use client";

import { useAuth } from "@clerk/nextjs";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useEffect, useRef, useState, type FormEvent } from "react";

import { EvidencePanel } from "@/components/research/evidence";
import { AnswerVerification } from "@/components/research/verification";
import { RetrievalTrace } from "@/components/research/trace";
import { Button, Feedback, primary } from "@/components/workspaces/forms";
import { ApiHttpError } from "@/lib/api-client";
import {
  retrievalProfiles,
  streamQuestion,
  type Citation,
  type EvidenceTarget,
  type VerificationMode,
  type RetrievalProfile,
  type Turn,
} from "@/lib/research";
import { keys, workspaceApi } from "@/lib/workspaces";

type Conversation = { id: string; title: string };
type Page<T> = { items: T[]; page: number; has_next: boolean };
type Path = `/workspaces/${string}`;
type ScopeDocument = { id: string; name: string; indexed: boolean };
type Choices = Page<ScopeDocument> & {
  max_question_length: number;
  max_top_k: number;
  max_hybrid_top_k?: number;
  default_retrieval_profile?: RetrievalProfile;
  generation_enabled: boolean;
  default_verification_mode?: VerificationMode;
  strict_verification_enabled?: boolean;
};
const field = "rounded-md border bg-background px-2 py-1";
const stages: Record<string, string> = {
  request_started: "Question saved",
  retrieval_started: "Searching indexed sources…",
  retrieval_completed: "Sources retrieved",
  semantic_retrieval_completed: "Semantic search complete",
  lexical_retrieval_completed: "Keyword search complete",
  rank_fusion_completed: "Search rankings combined",
  reranking_started: "Reranking passages locally…",
  reranking_completed: "Passages reranked",
  context_prepared: "Evidence prepared",
  generation_started: "Generating an answer…",
  verification_started: "Preparing claim verification…",
  claims_prepared: "Claims prepared",
  evidence_assessment_started: "Assessing claims against retrieved evidence…",
  verification_completed: "Evidence assessment complete",
  final_answer_prepared: "Saving the answer…",
};

export function ResearchAssistant({ workspaceId }: { workspaceId: string }) {
  const { userId } = useAuth();
  if (!userId) return null;
  return (
    <ResearchWorkspace
      key={`${userId}:${workspaceId}`}
      user={userId}
      workspace={workspaceId}
    />
  );
}

function ResearchWorkspace({
  user,
  workspace,
}: {
  user: string;
  workspace: string;
}) {
  const path = `/workspaces/${workspace}` as const;
  const root = [...keys.workspace(user, workspace), "research"] as const;
  const cache = useQueryClient();
  const [selected, setSelected] = useState<string | null>(null);
  const [page, setPage] = useState(1);
  const list = useQuery<Page<Conversation>>({
    queryKey: [...root, "conversations", page],
    queryFn: ({ signal }) =>
      workspaceApi(`${path}/conversations?page=${page}`, { signal }),
  });
  const create = useMutation({
    mutationFn: () =>
      workspaceApi<Conversation>(`${path}/conversations`, {
        method: "POST",
        body: {},
      }),
    onSuccess: (thread) => {
      setSelected(thread.id);
      setPage(1);
      return refresh();
    },
  });
  const refresh = () => cache.invalidateQueries({ queryKey: root });
  return (
    <section className="space-y-5">
      <header>
        <h1 className="text-2xl font-semibold">Research</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          Ask questions across the indexed documents in this workspace.
        </p>
      </header>
      <div className="grid gap-6 md:grid-cols-[15rem_minmax(0,1fr)]">
        <aside className="space-y-3">
          <Button
            className={primary}
            disabled={create.isPending}
            onClick={() => create.mutate()}
          >
            New conversation
          </Button>
          <Feedback error={create.error ?? list.error} />
          {list.isPending && <p role="status">Loading conversations…</p>}
          <nav aria-label="Conversations" className="space-y-1">
            {list.data?.items.map((thread) => (
              <button
                key={thread.id}
                type="button"
                onClick={() => setSelected(thread.id)}
                aria-current={selected === thread.id ? "true" : undefined}
                className="block w-full rounded-md px-3 py-2 text-left text-sm break-words hover:bg-muted aria-current:bg-muted"
              >
                {thread.title}
              </button>
            ))}
          </nav>
          <div className="flex flex-wrap gap-2">
            {page > 1 && (
              <Button onClick={() => setPage(page - 1)}>Previous</Button>
            )}
            {list.data?.has_next && (
              <Button onClick={() => setPage(page + 1)}>Next</Button>
            )}
          </div>
        </aside>
        {selected && !list.isError ? (
          <ConversationView
            key={selected}
            path={path}
            root={root}
            id={selected}
            removed={() => {
              setSelected(null);
              void refresh();
            }}
          />
        ) : (
          <div className="space-y-3 rounded-lg border bg-card p-5">
            <h2 className="font-medium">Start a research conversation</h2>
            <p className="text-sm text-muted-foreground">
              Upload and index source documents before asking questions. Your
              conversations are private to you in this workspace.
            </p>
            <Link href={`${path}/documents`} className="text-sm underline">
              Open document library
            </Link>
          </div>
        )}
      </div>
    </section>
  );
}

function ConversationView({
  path,
  root,
  id,
  removed,
}: {
  path: Path;
  root: readonly unknown[];
  id: string;
  removed: () => void;
}) {
  const cache = useQueryClient();
  const [page, setPage] = useState(1);
  const [docPage, setDocPage] = useState(1);
  const [question, setQuestion] = useState("");
  const [evidence, setEvidence] = useState<EvidenceTarget | null>(null);
  const evidencePanel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (evidence && window.matchMedia?.("(max-width: 1279px)").matches) {
      evidencePanel.current?.scrollIntoView({ block: "start" });
    }
  }, [evidence]);
  const [name, setName] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [strategy, setStrategy] = useState<"fixed" | "structure">("fixed");
  const [profileChoice, setProfile] = useState<RetrievalProfile | null>(null);
  const [verification, setVerification] = useState<VerificationMode | null>(
    null,
  );
  const [mode, setMode] = useState("exact");
  const [scope, setScope] = useState("workspace");
  const [selected, setSelected] = useState<string[]>([]);
  const [topK, setTopK] = useState("");
  const [pendingQuestion, setPendingQuestion] = useState("");
  const [status, setStatus] = useState("");
  const [error, setError] = useState<{
    message: string;
    runId?: string;
  } | null>(null);
  const active = useRef<AbortController | null>(null);
  const base = `${path}/conversations/${id}` as const;
  const refresh = () => cache.invalidateQueries({ queryKey: root });
  useEffect(
    () => () => {
      active.current?.abort();
    },
    [],
  );
  const info = useQuery<Conversation>({
    queryKey: [...root, id, "detail"],
    queryFn: ({ signal }) => workspaceApi(base, { signal }),
  });
  const history = useQuery<Page<Turn>>({
    queryKey: [...root, id, "turns", page],
    queryFn: ({ signal }) =>
      workspaceApi(`${base}/messages?page=${page}`, { signal }),
    refetchInterval: ({ state }) =>
      state.data?.items.some((turn) =>
        ["pending", "retrieving", "generating"].includes(turn.status),
      )
        ? 3000
        : false,
  });
  const documents = useQuery<Choices>({
    queryKey: [...root, "documents", strategy, docPage],
    queryFn: ({ signal }) =>
      workspaceApi(
        `${path}/research/documents?strategy=${strategy}&page=${docPage}`,
        { signal },
      ),
  });
  const rename = useMutation({
    mutationFn: (title: string) =>
      workspaceApi(base, { method: "PATCH", body: { title } }),
    onSuccess: () => {
      setName(null);
      return refresh();
    },
  });
  const remove = useMutation({
    mutationFn: () => workspaceApi(base, { method: "DELETE" }),
    onSuccess: removed,
  });

  const limit = documents.data?.max_question_length ?? 2000;
  const profile =
    profileChoice ?? documents.data?.default_retrieval_profile ?? "semantic";
  const topLimit = profile.startsWith("hybrid")
    ? (documents.data?.max_hybrid_top_k ?? 20)
    : (documents.data?.max_top_k ?? 30);
  const questionReady =
    !!question.trim() &&
    question.trim().length <= limit &&
    (!topK ||
      (Number(topK) >= 1 &&
        Number(topK) <= topLimit &&
        Number.isInteger(Number(topK)))) &&
    (scope === "workspace" || selected.length > 0);
  const otherActive = history.data?.items.some((turn) =>
    ["pending", "retrieving", "generating"].includes(turn.status),
  );

  async function submit(event?: FormEvent) {
    event?.preventDefault();
    if (
      !questionReady ||
      active.current ||
      otherActive ||
      info.isError ||
      documents.isError
    )
      return;
    const controller = new AbortController();
    active.current = controller;
    const text = question.trim();
    setError(null);
    setStatus("Starting research…");
    setPendingQuestion(text);
    setPage(1);
    try {
      await streamQuestion(
        `${base}/messages`,
        {
          request_id: crypto.randomUUID(),
          question: text,
          ...(profile === "lexical" ? {} : { mode }),
          ...(profileChoice ? { retrieval_strategy: profileChoice } : {}),
          ...(verification ? { verification_mode: verification } : {}),
          strategy,
          scope,
          document_ids: scope === "workspace" ? [] : selected,
          ...(topK ? { top_k: Number(topK) } : {}),
        },
        controller.signal,
        (event, value) => {
          if (stages[event]) setStatus(stages[event]);
          if (event === "request_failed") {
            const failure = value as { message?: string; run_id?: string };
            setError({
              message: failure.message ?? "Research failed.",
              runId: failure.run_id,
            });
          }
          if (event === "response_completed") setQuestion("");
        },
      );
    } catch (cause) {
      if (!controller.signal.aborted)
        setError(
          cause instanceof ApiHttpError
            ? cause
            : new Error(
                "Research connection ended. Check the conversation for updates.",
              ),
        );
    } finally {
      if (active.current === controller) {
        active.current = null;
        if (!controller.signal.aborted) {
          setPendingQuestion("");
          setStatus("");
        }
      }
      void refresh();
    }
  }

  function cancel() {
    active.current?.abort();
    setPendingQuestion("");
    setStatus("Cancelled");
  }

  const unavailable = info.error ?? history.error ?? documents.error;
  if (info.isError || history.isError) return <Feedback error={unavailable} />;

  const conversation = (
    <div className="min-w-0 space-y-5 rounded-lg border bg-card p-4 sm:p-6">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="mr-auto font-semibold break-words">
          {info.data?.title ?? "Conversation"}
        </h2>
        <Button
          disabled={!!pendingQuestion}
          onClick={() => setName(info.data?.title ?? "")}
        >
          Rename
        </Button>
        <Button
          disabled={!!pendingQuestion}
          onClick={() => setConfirmDelete(true)}
        >
          Delete
        </Button>
      </div>
      {name !== null && (
        <form
          className="flex flex-wrap gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            rename.mutate(name.trim());
          }}
        >
          <input
            aria-label="Conversation title"
            className={field}
            value={name}
            required
            maxLength={120}
            onChange={(e) => setName(e.target.value)}
          />
          <Button type="submit" disabled={rename.isPending || !name.trim()}>
            Save title
          </Button>
          <Button type="button" onClick={() => setName(null)}>
            Cancel rename
          </Button>
        </form>
      )}
      {confirmDelete && (
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <span>Delete this private conversation?</span>
          <Button disabled={remove.isPending} onClick={() => remove.mutate()}>
            Confirm deletion
          </Button>
          <Button onClick={() => setConfirmDelete(false)}>
            Keep conversation
          </Button>
        </div>
      )}
      <Feedback error={rename.error ?? remove.error ?? unavailable} />
      {error &&
        !history.data?.items.some(
          (turn) => turn.run_id === error.runId && turn.failure_message,
        ) && (
          <p role="alert" className="text-sm text-red-900">
            {error.message}
          </p>
        )}
      {history.isPending && <p role="status">Loading messages…</p>}
      {history.data?.has_next && (
        <Button onClick={() => setPage(page + 1)}>Older messages</Button>
      )}
      {page > 1 && (
        <Button onClick={() => setPage(page - 1)}>Newer messages</Button>
      )}
      <div className="space-y-4">
        {history.data?.items.map((turn) => (
          <article key={turn.run_id} className="space-y-2 border-b pb-4">
            <p className="font-medium whitespace-pre-wrap break-words">
              {turn.question}
            </p>
            {turn.failure_message && (
              <p className="text-sm text-muted-foreground">
                {turn.failure_message}
              </p>
            )}
            {turn.answer && (
              <>
                <AnswerText
                  text={turn.answer.text}
                  citations={turn.answer.citations}
                  selected={evidence}
                  open={setEvidence}
                />
                <AnswerVerification
                  root={root}
                  path={path}
                  conversation={id}
                  run={turn.run_id}
                  summary={turn.answer.verification}
                  openEvidence={setEvidence}
                />
                {turn.answer.limitations.map((message, index) => (
                  <p key={index} className="text-sm text-muted-foreground">
                    {message}
                  </p>
                ))}
                {turn.answer.citations.length > 0 && (
                  <h3 className="text-sm font-medium">Cited passages</h3>
                )}
                {turn.answer.citations.map((source) => (
                  <details
                    key={source.evidence_id}
                    className="rounded-md border p-2 text-sm"
                  >
                    <summary className="cursor-pointer break-words">
                      [{source.evidence_id}] {source.document_name}
                      {source.page_start &&
                        ` · p. ${source.page_start}${source.page_end !== source.page_start ? `–${source.page_end}` : ""}`}
                    </summary>
                    <p className="mt-2 text-muted-foreground">
                      {[
                        ...source.section_path,
                        `Source mapping ${source.mapping_quality}`,
                      ].join(" · ")}
                    </p>
                    <blockquote className="mt-2 whitespace-pre-wrap break-words">
                      {source.text}
                    </blockquote>
                    {source.message_id && (
                      <Button onClick={() => setEvidence(source)}>
                        Open cited PDF
                      </Button>
                    )}
                  </details>
                ))}
              </>
            )}
            <RetrievalTrace root={root} path={path} run={turn.run_id} />
          </article>
        ))}
      </div>
      {pendingQuestion && (
        <p className="font-medium whitespace-pre-wrap break-words">
          {pendingQuestion}
        </p>
      )}
      {status && (
        <p role="status" className="text-sm text-muted-foreground">
          {status}
        </p>
      )}
      {!documents.isPending &&
        documents.data?.items.every((item) => !item.indexed) &&
        !documents.data?.has_next &&
        docPage === 1 && (
          <p className="text-sm text-muted-foreground">
            No indexed documents are available for this strategy.{" "}
            <Link href={`${path}/documents`} className="underline">
              Open document library
            </Link>
          </p>
        )}
      <form onSubmit={submit} className="space-y-3">
        <div className="flex flex-wrap gap-3 text-sm">
          <label className="space-y-1">
            Scope
            <select
              className={`${field} ml-2`}
              value={scope}
              onChange={(e) => setScope(e.target.value)}
            >
              <option value="workspace">Entire workspace</option>
              <option value="selected_documents">Selected documents</option>
            </select>
          </label>
        </div>
        <details className="space-y-3 text-sm">
          <summary className="cursor-pointer">Search options</summary>
          {documents.data?.strict_verification_enabled && (
            <div className="mt-2 flex flex-wrap items-center gap-2">
              <label htmlFor="research-grounding">Grounding</label>
              <select
                id="research-grounding"
                className={field}
                value={
                  verification ??
                  documents.data.default_verification_mode ??
                  "disabled"
                }
                onChange={(event) =>
                  setVerification(event.target.value as VerificationMode)
                }
                aria-describedby="verification-mode-help"
              >
                <option value="disabled">Standard</option>
                <option value="strict">Evidence verification</option>
              </select>
              <span
                id="verification-mode-help"
                className="text-muted-foreground"
              >
                Evidence verification assesses claims locally and may take
                longer.
              </span>
            </div>
          )}
          <div className="flex flex-wrap gap-3">
            <label className="space-y-1">
              Retrieval profile
              <select
                className={`${field} ml-2`}
                value={profile}
                onChange={(event) =>
                  setProfile(event.target.value as RetrievalProfile)
                }
              >
                {Object.entries(retrievalProfiles).map(([value, label]) => (
                  <option key={value} value={value}>
                    {label}
                  </option>
                ))}
              </select>
            </label>
            <label className="space-y-1">
              Chunking
              <select
                className={`${field} ml-2`}
                value={strategy}
                onChange={(e) => {
                  setStrategy(
                    e.target.value === "structure" ? "structure" : "fixed",
                  );
                  setSelected([]);
                  setDocPage(1);
                }}
              >
                <option value="fixed">Fixed-size</option>
                <option value="structure">Structure-aware</option>
              </select>
            </label>
            {profile !== "lexical" && (
              <label className="space-y-1">
                Vector algorithm
                <select
                  className={`${field} ml-2`}
                  value={mode}
                  onChange={(e) => setMode(e.target.value)}
                >
                  <option value="exact">Exact</option>
                  <option value="approximate">HNSW</option>
                </select>
              </label>
            )}
            <label className="space-y-1">
              Top-K
              <input
                type="number"
                min={1}
                max={topLimit}
                className={`${field} ml-2 w-20`}
                value={topK}
                onChange={(e) => setTopK(e.target.value)}
                placeholder="8"
              />
            </label>
          </div>
        </details>
        {scope === "selected_documents" && (
          <fieldset className="space-y-1 rounded-md border p-3 text-sm">
            <legend>Documents ({selected.length} selected)</legend>
            {documents.data?.items.map((item) => (
              <label key={item.id} className="flex items-start gap-2 break-all">
                <input
                  type="checkbox"
                  disabled={
                    !item.indexed ||
                    (selected.length >= 50 && !selected.includes(item.id))
                  }
                  checked={selected.includes(item.id)}
                  onChange={(e) =>
                    setSelected(
                      e.target.checked
                        ? [...selected, item.id]
                        : selected.filter((id) => id !== item.id),
                    )
                  }
                />
                {item.name}
                {!item.indexed && " · Indexing required"}
              </label>
            ))}
            <div className="flex gap-2">
              {docPage > 1 && (
                <Button onClick={() => setDocPage(docPage - 1)}>
                  Previous documents
                </Button>
              )}
              {documents.data?.has_next && (
                <Button onClick={() => setDocPage(docPage + 1)}>
                  Next documents
                </Button>
              )}
            </div>
          </fieldset>
        )}
        <label
          className="block text-sm font-medium"
          htmlFor="research-question"
        >
          Question
        </label>
        <textarea
          id="research-question"
          value={question}
          maxLength={limit}
          rows={3}
          required
          className={`${field} w-full`}
          placeholder="Ask a self-contained question about your sources"
          onChange={(event) => setQuestion(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
              event.preventDefault();
              if (event.currentTarget.form?.reportValidity()) void submit();
            }
          }}
        />
        <p className="text-sm text-muted-foreground">
          Submitting sends your question and selected evidence excerpts to
          Gemini. Each question is searched on its own.
        </p>
        {documents.data && !documents.data.generation_enabled && (
          <p className="text-sm text-muted-foreground">
            Gemini is unconfigured on this server.
          </p>
        )}
        <div className="flex gap-2">
          <Button
            type="submit"
            className={primary}
            disabled={!questionReady || !!pendingQuestion || otherActive}
          >
            Ask question
          </Button>
          {pendingQuestion && (
            <Button type="button" onClick={cancel}>
              Cancel request
            </Button>
          )}
        </div>
      </form>
    </div>
  );

  return (
    <div className={evidence ? "grid min-w-0 gap-4 xl:grid-cols-2" : "min-w-0"}>
      {evidence && (
        <div
          ref={evidencePanel}
          className="min-w-0 xl:order-last xl:sticky xl:top-3 xl:self-start"
        >
          <EvidencePanel
            root={root}
            path={path}
            conversation={id}
            source={evidence}
            close={() => setEvidence(null)}
          />
        </div>
      )}
      {conversation}
    </div>
  );
}

function AnswerText({
  text,
  citations,
  selected,
  open,
}: {
  text: string;
  citations: Citation[];
  selected: EvidenceTarget | null;
  open: (source: Citation) => void;
}) {
  const sources = new Map(
    citations.map((source, index) => [
      source.evidence_id,
      { source, number: index + 1 },
    ]),
  );
  return (
    <div className="space-y-2 break-words">
      {text.split(/\n{2,}/).map((paragraph, index) => (
        <p key={index} className="whitespace-pre-wrap">
          {paragraph.split(/(\*\*[^*\n]+\*\*)/g).map((part, i) => {
            const bold = part.startsWith("**") && part.endsWith("**");
            const fragments = (bold ? part.slice(2, -2) : part)
              .split(/(\[\s*E\d+(?:(?:\s*[,;]\s*|\s+)E\d+)*\s*\](?!\())/g)
              .map((fragment, j) => {
                if (j % 2 === 0) return fragment;
                const references = [...fragment.matchAll(/E\d+/g)].map(
                  ([reference]) => sources.get(reference),
                );
                if (references.some((item) => !item?.source.message_id))
                  return fragment;
                return references.map(
                  (item, citationIndex) =>
                    item && (
                      <button
                        key={`${j}:${citationIndex}`}
                        type="button"
                        className="rounded px-0.5 text-primary underline aria-pressed:bg-muted"
                        aria-label={`Citation ${item.number}, ${item.source.document_name}`}
                        aria-pressed={
                          selected?.message_id === item.source.message_id &&
                          selected?.evidence_id === item.source.evidence_id
                        }
                        onClick={() => open(item.source)}
                      >
                        [{item.number}]
                      </button>
                    ),
                );
              });
            return bold ? (
              <strong key={i}>{fragments}</strong>
            ) : (
              <span key={i}>{fragments}</span>
            );
          })}
        </p>
      ))}
    </div>
  );
}
