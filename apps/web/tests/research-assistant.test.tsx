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

const { workspaceApi, streamQuestion } = vi.hoisted(() => ({
  workspaceApi: vi.fn(),
  streamQuestion: vi.fn(),
}));
vi.mock("@clerk/nextjs", () => ({
  useAuth: () => ({ userId: "private-user" }),
}));
vi.mock("@/lib/workspaces", async (original) => ({
  ...(await original<typeof import("@/lib/workspaces")>()),
  workspaceApi,
}));
vi.mock("@/lib/research", () => ({ streamQuestion }));

const first = "workspace-1";
const second = "workspace-2";
const thread = { id: "thread-1", title: "Lab notebook" };

function setup(options: { empty?: boolean; forbidden?: boolean } = {}) {
  let answered = false;
  const calls: string[] = [];
  workspaceApi.mockImplementation(
    async (path: string, { method }: { method?: string } = {}) => {
      calls.push(path);
      if (path.includes(`/${second}/`) && options.forbidden)
        throw new Error("Denied");
      if (path.endsWith("/conversations") && method === "POST") return thread;
      if (path.includes("/conversations?"))
        return { items: options.empty ? [] : [thread] };
      if (path.includes("/research/documents"))
        return {
          items: [
            { id: "indexed-doc", name: "Research.pdf", indexed: true },
            { id: "unindexed-doc", name: "Draft.pdf", indexed: false },
          ],
          max_top_k: 30,
          max_question_length: 500,
          generation_enabled: true,
        };
      if (path.includes("/messages?"))
        return {
          items: answered
            ? [
                {
                  run_id: "run-1",
                  request_id: "request-1",
                  status: "completed",
                  question: "How much?",
                  answer: {
                    text: "**Eighteen** [E1]. <img src=x onerror=alert(1)>",
                    status: "answered",
                    limitations: [],
                    citations: [
                      {
                        evidence_id: "E1",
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
      if (path.includes("/retrieval-runs/"))
        return {
          configuration: { mode: "exact", strategy: "fixed", top_k: 8 },
          scope: { type: "selected_documents", document_ids: ["indexed-doc"] },
          metrics: { total_ms: 12, candidate_count: 1, context_count: 1 },
          llm: { model: "gemini" },
          candidates: [
            {
              rank: 1,
              document_name: "Research.pdf",
              cosine_similarity: 0.8,
              evidence_id: "E1",
              cited: true,
            },
          ],
        };
      return thread;
    },
  );
  let resolve: () => void = () => {};
  streamQuestion.mockImplementation(async (_path, _body, _signal, receive) => {
    receive("request_started", {});
    receive("retrieval_started", {});
    await new Promise<void>((done) => {
      resolve = done;
    });
    answered = true;
    receive("response_completed", {});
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
  };
}

beforeEach(() => {
  workspaceApi.mockReset();
  streamQuestion.mockReset();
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
  expect(document.querySelector("img")).toBeNull();
  fireEvent.click(screen.getByText(/\[E1\] Research.pdf/));
  expect(screen.getByText("The basin lost 18 mL.")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Show retrieval trace" }));
  expect(await screen.findByText(/cosine similarity 0.800/)).toBeTruthy();
  app.switchWorkspace();
  await waitFor(() =>
    expect(app.calls.some((path) => path.includes(second))).toBe(true),
  );
  expect(screen.queryByText("Eighteen")).toBeNull();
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
