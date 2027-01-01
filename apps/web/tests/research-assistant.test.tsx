import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { ResearchAssistant } from "@/components/research/assistant";
import type { VerificationSummary } from "@/lib/research";

const { workspaceApi, streamQuestion, auth } = vi.hoisted(() => ({
  workspaceApi: vi.fn(),
  streamQuestion: vi.fn(),
  auth: { userId: "private-user" },
}));
vi.mock("@clerk/nextjs", () => ({
  useAuth: () => auth,
}));
vi.mock("@/lib/workspaces", async (original) => ({
  ...(await original<typeof import("@/lib/workspaces")>()),
  workspaceApi,
}));
vi.mock("@/lib/research", async (original) => ({
  ...(await original<typeof import("@/lib/research")>()),
  streamQuestion,
}));
vi.mock("@/components/pdf/viewer", () => ({
  PdfViewer: ({
    contentUrl,
    close,
  }: {
    contentUrl: string;
    close: () => void;
  }) => (
    <div>
      <p>{contentUrl}</p>
      <button onClick={close}>Close PDF</button>
    </div>
  ),
}));

const first = "workspace-1";
const second = "workspace-2";
const thread = { id: "thread-1", title: "Lab notebook" };

function setup(
  options: {
    empty?: boolean;
    forbidden?: boolean;
    failure?: string;
    verification?: VerificationSummary;
  } = {},
) {
  let answered = false;
  const calls: string[] = [];
  workspaceApi.mockImplementation(
    async (path: string, { method }: { method?: string } = {}) => {
      calls.push(path);
      if (path.includes(`/${second}/`) && options.forbidden)
        throw new Error("Denied");
      if (path.endsWith("/conversations") && method === "POST") return thread;
      if (path.includes("/conversations?"))
        return {
          items:
            options.empty || auth.userId !== "private-user" ? [] : [thread],
        };
      if (path.includes("/research/documents"))
        return {
          items: [
            { id: "indexed-doc", name: "Research.pdf", indexed: true },
            { id: "unindexed-doc", name: "Draft.pdf", indexed: false },
          ],
          max_top_k: 30,
          max_question_length: 500,
          generation_enabled: true,
          strict_verification_enabled: !!options.verification,
          default_verification_mode: "disabled",
        };
      if (path.includes("/messages?"))
        return {
          items: answered
            ? [
                {
                  run_id: "run-1",
                  request_id: "request-1",
                  status: options.failure ? "failed" : "completed",
                  question: "How much?",
                  failure_message: options.failure,
                  answer: options.failure
                    ? null
                    : {
                        text: "**Eighteen** [E1]. <img src=x onerror=alert(1)>",
                        status: "answered",
                        limitations: [],
                        verification: options.verification,
                        citations: [
                          {
                            evidence_id: "E1",
                            message_id: "answer-1",
                            document_id: "indexed-doc",
                            document_name: "Research.pdf",
                            page_start: 1,
                            page_end: 2,
                            section_path: ["Results"],
                            mapping_quality: "approximate",
                            text: "The basin lost 18 mL.",
                          },
                        ],
                      },
                },
              ]
            : [],
        };
      if (path.endsWith("/verification")) {
        return {
          summary: options.verification,
          message_id: "answer-1",
          configuration: {
            model: "cross-encoder/nli",
            revision: "1234567890123456",
          },
          claims: [
            {
              id: "C1",
              text: "The actuator overheated.",
              status: "contradicted",
              reasons: ["contradiction_signal"],
              supporting_evidence_ids: [],
              contradicting_evidence_ids: ["E2"],
            },
          ],
          evidence: {
            E2: {
              document_id: "indexed-doc",
              document_name: "Research.pdf",
              page_start: 2,
            },
          },
        };
      }
      if (path.includes("/retrieval-runs/") && !path.includes("/verification/"))
        return {
          configuration: { mode: "approximate", strategy: "fixed", top_k: 8 },
          scope: { type: "selected_documents", document_ids: ["indexed-doc"] },
          metrics: {
            total_ms: 12,
            candidate_count: 1,
            context_count: 1,
            actual_mode: "exact",
            fallback_reason: "planner",
          },
          llm: { model: "gemini" },
          candidates: [
            {
              rank: 1,
              document_name: "Research.pdf",
              cosine_similarity: 0.8,
              semantic_rank: 2,
              lexical_rank: 1,
              fusion_rank: 1,
              final_rank: 1,
              evidence_id: "E1",
              cited: true,
            },
          ],
        };
      if (
        path.endsWith("/messages/answer-1/citations/E1") ||
        path.endsWith("/verification/evidence/E2")
      ) {
        return {
          document_id: "indexed-doc",
          document_name: "Research.pdf",
          availability: "available",
          precision: "page_only",
          pages: [{ page_number: 2, precision: "page_only", regions: [] }],
          section_path: ["Results"],
          quote: "The basin lost 18 mL.",
        };
      }
      return thread;
    },
  );
  let resolve: () => void = () => {};
  streamQuestion.mockImplementation(async (_path, _body, _signal, receive) => {
    receive("request_started", {});
    receive("retrieval_started", {});
    if (options.verification) receive("evidence_assessment_started", {});
    await new Promise<void>((done) => {
      resolve = done;
    });
    answered = true;
    if (options.failure) {
      receive("request_failed", { run_id: "run-1", message: options.failure });
    } else {
      receive("response_completed", {});
    }
  });
  const cache = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const view = render(
    <QueryClientProvider client={cache}>
      <ResearchAssistant workspaceId={first} />
    </QueryClientProvider>,
  );
  return {
    calls,
    finish: () => resolve(),
    switchWorkspace: () =>
      view.rerender(
        <QueryClientProvider client={cache}>
          <ResearchAssistant workspaceId={second} />
        </QueryClientProvider>,
      ),
    switchUser: () => {
      auth.userId = "another-user";
      view.rerender(
        <QueryClientProvider client={cache}>
          <ResearchAssistant workspaceId={first} />
        </QueryClientProvider>,
      );
    },
  };
}

beforeEach(() => {
  auth.userId = "private-user";
  workspaceApi.mockReset();
  streamQuestion.mockReset();
});

it("reloads conversation history when the authenticated identity changes", async () => {
  const app = setup();
  fireEvent.click(await screen.findByRole("button", { name: thread.title }));
  expect(await screen.findByLabelText("Question")).toBeTruthy();
  app.switchUser();
  await waitFor(() =>
    expect(
      app.calls.filter((path) => path.includes("/conversations?")).length,
    ).toBe(2),
  );
  expect(screen.queryByRole("button", { name: thread.title })).toBeNull();
  expect(screen.queryByLabelText("Question")).toBeNull();
});
afterEach(cleanup);

it("shows an empty research workspace and creates a conversation", async () => {
  setup({ empty: true });
  expect(screen.getByText("Start a research conversation")).toBeTruthy();
  expect(
    screen.getByRole("link", { name: "Open document library" }),
  ).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "New conversation" }));
  expect(await screen.findByLabelText("Question")).toBeTruthy();
});

it("streams a scoped question once, then shows safe cited passages and retrieval details", async () => {
  const app = setup({ forbidden: true });
  fireEvent.click(await screen.findByRole("button", { name: thread.title }));
  fireEvent.change(await screen.findByLabelText("Scope"), {
    target: { value: "selected_documents" },
  });
  fireEvent.click(await screen.findByLabelText("Research.pdf"));
  expect(
    (screen.getByLabelText("Draft.pdf · Indexing required") as HTMLInputElement)
      .disabled,
  ).toBe(true);
  fireEvent.change(screen.getByLabelText("Question"), {
    target: { value: "How much?" },
  });
  const submit = screen.getByRole("button", { name: "Ask question" });
  fireEvent.click(submit);
  fireEvent.click(submit);
  expect(await screen.findByText("Searching indexed sources…")).toBeTruthy();
  expect(streamQuestion).toHaveBeenCalledTimes(1);
  expect(streamQuestion.mock.calls[0][1]).toMatchObject({
    scope: "selected_documents",
    document_ids: ["indexed-doc"],
  });
  await act(async () => app.finish());
  expect(await screen.findByText("Eighteen")).toBeTruthy();
  expect(screen.getByText("Not independently verified")).toBeTruthy();
  expect(document.querySelector("img")).toBeNull();
  fireEvent.click(
    screen.getByRole("button", { name: "Citation 1, Research.pdf" }),
  );
  expect(await screen.findByText("Page only · Pages 2")).toBeTruthy();
  expect(
    screen.getByText(
      `/api/verity/workspaces/${first}/documents/indexed-doc/content`,
    ),
  ).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Close PDF" }));
  fireEvent.click(screen.getByText(/\[E1\] Research.pdf/));
  expect(screen.getByText("The basin lost 18 mL.")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Show retrieval trace" }));
  expect(await screen.findByText(/Semantic #2 · cosine 0.800/)).toBeTruthy();
  expect(screen.getByText(/Keyword #1/)).toBeTruthy();
  expect(screen.getByText(/Reranker #—/)).toBeTruthy();
  expect(screen.getByText(/Final #1/)).toBeTruthy();
  expect(
    screen.getByText(/requested approximate, fallback planner/),
  ).toBeTruthy();
  app.switchWorkspace();
  await waitFor(() =>
    expect(app.calls.some((path) => path.includes(second))).toBe(true),
  );
  expect(screen.queryByText("Eighteen")).toBeNull();
});

it.each(["semantic", "lexical", "hybrid", "hybrid_reranked"])(
  "submits the %s profile and renders new stream events",
  async (profile) => {
    setup();
    let notify: (event: string, value: unknown) => void = () => {};
    let finish: () => void = () => {};
    streamQuestion.mockImplementation(
      async (_path, _body, _signal, receive) => {
        notify = receive;
        await new Promise<void>((done) => {
          finish = done;
        });
      },
    );
    fireEvent.click(await screen.findByRole("button", { name: thread.title }));
    fireEvent.click(screen.getByText("Search options"));
    fireEvent.change(screen.getByLabelText("Retrieval profile"), {
      target: { value: profile },
    });
    fireEvent.change(screen.getByLabelText("Question"), {
      target: { value: "How much?" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Ask question" }));
    expect(streamQuestion.mock.calls[0][1].retrieval_strategy).toBe(profile);
    expect(streamQuestion.mock.calls[0][1].mode).toBe(
      profile === "lexical" ? undefined : "exact",
    );
    act(() => notify("rank_fusion_completed", {}));
    expect(screen.getByText("Search rankings combined")).toBeTruthy();
    act(() => notify("reranking_started", {}));
    expect(screen.getByText("Reranking passages locally…")).toBeTruthy();
    await act(async () => {
      notify("request_failed", {
        message: "Install the pinned local reranker model to use this profile.",
      });
      finish();
    });
    expect((await screen.findByRole("alert")).textContent).toMatch(
      /Install the pinned local reranker/,
    );
  },
);

it("shows a saved research failure once", async () => {
  const message = "The answer contained invalid source references.";
  const app = setup({ failure: message });
  fireEvent.click(await screen.findByRole("button", { name: thread.title }));
  fireEvent.change(await screen.findByLabelText("Question"), {
    target: { value: "How much?" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Ask question" }));
  await act(async () => app.finish());
  const turn = await screen.findByRole("article");
  expect(turn.textContent).toContain(message);
  expect(screen.getAllByText(message)).toHaveLength(1);
});

it("reports provider failures and submits workspace scope by default", async () => {
  setup();
  streamQuestion.mockImplementation(async (_path, _body, _signal, receive) => {
    receive("request_failed", { message: "Answer generation timed out." });
  });
  fireEvent.click(await screen.findByRole("button", { name: thread.title }));
  fireEvent.change(await screen.findByLabelText("Question"), {
    target: { value: "How much?" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Ask question" }));
  expect(await screen.findByText("Answer generation timed out.")).toBeTruthy();
  expect(streamQuestion.mock.calls[0][1]).toMatchObject({
    scope: "workspace",
    document_ids: [],
  });
});

it.each([
  ["supported", "Supported by retrieved evidence"],
  ["partially_supported", "Partially supported"],
  ["conflicting_evidence", "Conflicting evidence"],
  ["insufficient_evidence", "Insufficient evidence"],
  ["verification_unavailable", "Verification unavailable"],
] as const)(
  "shows the %s outcome from persisted history",
  async (status, label) => {
    const app = setup({
      verification: { mode: "strict", status, claim_count: 1 },
    });
    fireEvent.click(await screen.findByRole("button", { name: thread.title }));
    fireEvent.click(screen.getByText("Search options"));
    fireEvent.change(await screen.findByLabelText("Grounding"), {
      target: { value: "strict" },
    });
    fireEvent.change(screen.getByLabelText("Question"), {
      target: { value: "How much?" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Ask question" }));
    expect(streamQuestion.mock.calls[0][1]).toMatchObject({
      verification_mode: "strict",
    });
    expect(
      screen.getByText("Assessing claims against retrieved evidence…"),
    ).toBeTruthy();
    expect(screen.queryByText("The actuator overheated.")).toBeNull();
    await act(async () => app.finish());
    expect(
      await screen.findByText(`${label} · Claim assessments`),
    ).toBeTruthy();
    expect(app.calls.some((path) => path.endsWith("/verification"))).toBe(
      false,
    );
  },
);

it("opens assessed PDF evidence only after expanding the technical claim panel", async () => {
  const app = setup({
    verification: {
      mode: "strict",
      status: "partially_supported",
      claim_count: 1,
      unsupported_count: 1,
    },
  });
  fireEvent.click(await screen.findByRole("button", { name: thread.title }));
  fireEvent.change(await screen.findByLabelText("Question"), {
    target: { value: "How much?" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Ask question" }));
  await act(async () => app.finish());
  const summary = await screen.findByText(
    "Partially supported · Claim assessments",
  );
  const details = summary.closest("details");
  expect(details).not.toBeNull();
  fireEvent(details!, new Event("toggle", { bubbles: true }));
  if (details) details.open = true;
  fireEvent(details!, new Event("toggle", { bubbles: true }));
  expect(await screen.findByText("The actuator overheated.")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: /Contradiction \[E2\]/ }));
  expect(await screen.findByText("Page only · Pages 2")).toBeTruthy();
  expect(
    app.calls.some((path) => path.endsWith("/verification/evidence/E2")),
  ).toBe(true);
  app.switchWorkspace();
  expect(screen.queryByText("The actuator overheated.")).toBeNull();
});
