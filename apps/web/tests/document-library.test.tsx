import {
  focusManager,
  QueryClient,
  QueryClientProvider,
} from "@tanstack/react-query";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import {
  afterEach,
  beforeAll,
  beforeEach,
  describe,
  expect,
  it,
  vi,
} from "vitest";

import { DocumentLibrary } from "@/components/documents/library";
import { ApiHttpError } from "@/lib/api-client";
import {
  INGESTION_POLL_MS,
  type Document,
  type IngestionStatus,
  type StorageStatus,
} from "@/lib/documents";
import { type Role } from "@/lib/workspaces";

const { workspaceApi, uploadPdf, auth } = vi.hoisted(() => ({
  workspaceApi: vi.fn(),
  uploadPdf: vi.fn(),
  auth: { userId: "user-alice", getToken: async () => "test-token" },
}));

vi.mock("@clerk/nextjs", () => ({ useAuth: () => auth }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ replace: vi.fn() }) }));
vi.mock("@/lib/workspaces", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/workspaces")>()),
  workspaceApi,
}));
vi.mock("@/lib/documents", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/documents")>()),
  uploadPdf,
}));

const one = "91e7951f-3ba8-447b-8c57-fc08d8150296";
const two = "e9f7d75c-5b80-4d76-8fc9-78cbd99b7361";
const attrs = {
  apiOrigin: "http://localhost:8000",
  maxSize: 1024,
  concurrency: 2,
};

function pdf(name: string, storage: StorageStatus = "uploaded"): Document {
  return {
    id: one,
    name,
    original_filename: "Report.pdf",
    content_type: "application/pdf",
    size_bytes: 128,
    storage_status: storage,
    ingestion_status: "not_started",
    failure_code: null,
    created_at: "2026-12-29T12:00:00Z",
    updated_at: "2026-12-29T12:00:00Z",
    uploaded_at: "2026-12-29T12:00:00Z",
  };
}

function respond(role: Role, docs: Document[]) {
  workspaceApi.mockImplementation(async (path: string) => {
    if (path.includes("/documents?"))
      return { items: docs, page: 1, page_size: 20, has_more: false };
    return { id: path.split("/")[2], name: "Workspace", role };
  });
}

function open(workspaceId = one) {
  const cache = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const view = render(
    <QueryClientProvider client={cache}>
      <DocumentLibrary workspaceId={workspaceId} upload={attrs} />
    </QueryClientProvider>,
  );
  return {
    cache,
    switchWorkspace: (id: string) =>
      view.rerender(
        <QueryClientProvider client={cache}>
          <DocumentLibrary workspaceId={id} upload={attrs} />
        </QueryClientProvider>,
      ),
  };
}

beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function () {
    this.setAttribute("open", "");
  };
  HTMLDialogElement.prototype.close = function () {
    this.removeAttribute("open");
  };
});

beforeEach(() => {
  workspaceApi.mockReset();
  uploadPdf.mockReset();
  auth.userId = "user-alice";
});

afterEach(() => {
  cleanup();
  focusManager.setFocused(undefined);
  vi.useRealTimers();
});

describe("document library", () => {
  it("shows a usable empty state with the configured upload limit", async () => {
    respond("owner", []);
    open();
    expect(
      await screen.findByText("No documents have been added yet."),
    ).toBeTruthy();
    expect(screen.getByText("Up to 1.0 KiB per PDF.")).toBeTruthy();
  });

  it.each(["owner", "editor", "viewer"] satisfies Role[])(
    "renders document metadata and %s controls",
    async (role) => {
      respond(role, [
        pdf("Evidence report"),
        { ...pdf("Failed upload", "upload_failed"), id: two },
      ]);
      open();
      expect(await screen.findByText("Evidence report")).toBeTruthy();
      expect(screen.getByText(/Uploaded · Awaiting parsing/)).toBeTruthy();
      const row = screen.getByText("Evidence report").closest("li")!;
      expect(within(row).getByText(/PDF · 128 B/)).toBeTruthy();
      expect(
        screen.getByRole("button", { name: "Download Evidence report" }),
      ).toBeTruthy();
      expect(
        screen.queryByRole("button", { name: "Download Failed upload" }),
      ).toBeNull();
      const upload = screen.queryByLabelText("Choose PDFs or drop them here");
      const rename = screen.queryByRole("button", {
        name: "Rename Evidence report",
      });
      const remove = screen.queryByRole("button", {
        name: "Delete Evidence report",
      });
      for (const control of [upload, rename, remove]) {
        expect(Boolean(control)).toBe(role !== "viewer");
      }
    },
  );

  it("validates selection and reports individual upload outcomes", async () => {
    respond("editor", []);
    uploadPdf.mockImplementation(
      async (_url, file, _token, _signal, progress) => {
        progress(45);
        if (file.name === "duplicate.pdf")
          throw new ApiHttpError(
            409,
            null,
            "duplicate_document",
            "Already exists",
          );
        if (file.name === "failure.pdf") throw new Error("Storage unavailable");
        return pdf(file.name);
      },
    );
    open();
    const input = await screen.findByLabelText("Choose PDFs or drop them here");
    fireEvent.change(input, {
      target: {
        files: [
          new File(["wrong"], "wrong.txt", { type: "text/plain" }),
          new File(["too big".repeat(200)], "large.pdf", {
            type: "application/pdf",
          }),
          new File(["pdf"], "good.pdf", { type: "application/pdf" }),
          new File(["pdf"], "duplicate.pdf", { type: "application/pdf" }),
          new File(["pdf"], "failure.pdf", { type: "application/pdf" }),
        ],
      },
    });
    expect(screen.getByText("Choose a PDF file.")).toBeTruthy();
    expect(
      screen.getByText("The file exceeds the 1.0 KiB limit."),
    ).toBeTruthy();
    fireEvent.click(
      screen.getByRole("button", { name: "Upload selected PDFs" }),
    );
    expect(await screen.findByText("Uploaded")).toBeTruthy();
    expect(
      await screen.findByText("This PDF is already in this workspace."),
    ).toBeTruthy();
    expect(await screen.findByText("Storage unavailable")).toBeTruthy();
    expect(uploadPdf).toHaveBeenCalledTimes(3);
    await waitFor(() =>
      expect(screen.getAllByRole("button", { name: "Retry" })).toHaveLength(2),
    );
  });

  it("renames and requires confirmation before deleting", async () => {
    let docs = [pdf("Evidence report")];
    workspaceApi.mockImplementation(async (path, options) => {
      if (path.includes("/documents?")) return { items: docs, has_more: false };
      if (options?.method === "PATCH") {
        docs = [pdf(options.body.name)];
        return docs[0];
      }
      if (options?.method === "DELETE") {
        docs = [];
        return;
      }
      return { id: one, name: "Workspace", role: "owner" };
    });
    open();
    fireEvent.click(
      await screen.findByRole("button", { name: "Rename Evidence report" }),
    );
    const dialog = screen.getByRole("dialog");
    expect(
      (within(dialog).getByLabelText("New name") as HTMLInputElement).value,
    ).toBe("Evidence report");
    fireEvent.change(within(dialog).getByLabelText("New name"), {
      target: { value: "Updated report" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save name" }));
    expect(await screen.findByText("Updated report")).toBeTruthy();
    fireEvent.click(
      screen.getByRole("button", { name: "Delete Updated report" }),
    );
    expect(
      within(screen.getByRole("dialog")).getByText("Updated report"),
    ).toBeTruthy();
    expect(
      workspaceApi.mock.calls.some(
        ([, options]) => options?.method === "DELETE",
      ),
    ).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Confirm deletion" }));
    expect(
      await screen.findByText("No documents have been added yet."),
    ).toBeTruthy();
  });

  it("does not display another workspace's private document data", async () => {
    workspaceApi.mockImplementation(async (path: string) => {
      const workspaceId = path.split("/")[2];
      if (!path.includes("/documents?"))
        return { id: workspaceId, name: "Workspace", role: "viewer" };
      return {
        items: [
          {
            ...pdf(
              workspaceId === one
                ? "First workspace evidence"
                : "Second workspace evidence",
            ),
            ingestion_status: workspaceId === one ? "processing" : "parsed",
          },
        ],
        has_more: false,
      };
    });
    const instance = open();
    expect(await screen.findByText("First workspace evidence")).toBeTruthy();
    instance.switchWorkspace(two);
    expect(screen.queryByText("First workspace evidence")).toBeNull();
    expect(await screen.findByText("Second workspace evidence")).toBeTruthy();
    const documentCaches = instance.cache
      .getQueryCache()
      .getAll()
      .filter((query) => query.queryKey.includes("documents"));
    expect(documentCaches).toHaveLength(2);
    expect(
      documentCaches.every((query) => query.queryKey[0] === "user-alice"),
    ).toBe(true);
  });
  it.each([
    ["pending", null, "Queued"],
    ["processing", null, "Processing"],
    ["retry_wait", null, "Retry scheduled"],
    ["parsed", null, "Parsed"],
    ["failed", "invalid_pdf", "Processing failed"],
    ["failed", "ocr_required", "OCR required"],
  ] as const)(
    "displays %s ingestion with its real status",
    async (status, failure, label) => {
      respond("viewer", [
        {
          ...pdf("Evidence"),
          ingestion_status: status,
          ingestion_failure_code: failure,
        },
      ]);
      open();
      const row = (await screen.findByText("Evidence")).closest("li")!;
      expect(within(row).getByText(`Uploaded · ${label}`)).toBeTruthy();
    },
  );

  it("polls while work is active and stops after parsing completes", async () => {
    let state: IngestionStatus = "pending";
    focusManager.setFocused(true);
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
    workspaceApi.mockImplementation(async (path: string) =>
      path.includes("/documents?")
        ? {
            items: [{ ...pdf("Evidence"), ingestion_status: state }],
            has_more: false,
          }
        : { id: one, name: "Workspace", role: "viewer" },
    );
    open();
    expect(await screen.findByText("Uploaded · Queued")).toBeTruthy();
    state = "processing";
    await act(async () => {
      await vi.advanceTimersByTimeAsync(INGESTION_POLL_MS);
    });
    expect(await screen.findByText("Uploaded · Processing")).toBeTruthy();
    state = "parsed";
    await act(async () => {
      await vi.advanceTimersByTimeAsync(INGESTION_POLL_MS);
    });
    expect(await screen.findByText("Uploaded · Parsed")).toBeTruthy();
    const reads = workspaceApi.mock.calls.filter(([path]) =>
      path.includes("/documents?"),
    ).length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(INGESTION_POLL_MS * 3);
    });
    expect(
      workspaceApi.mock.calls.filter(([path]) => path.includes("/documents?")),
    ).toHaveLength(reads);
  });

  it.each(["viewer", "editor", "owner"] as const)(
    "%s sees a previous successful parse with role-appropriate reprocessing",
    async (role) => {
      let state: IngestionStatus = "failed";
      const userStatus = () => ({
        ingestion_status: state,
        latest_job: {
          id: "new-job",
          parser_name: "pymupdf",
          parser_version: "2.3",
          attempt_count: 1,
          max_attempts: 3,
          failure_code: "invalid_pdf",
          failure_message: "The PDF is damaged or cannot be read.",
        },
        parsed: {
          ingestion_job_id: "old-job",
          parser_name: "pymupdf",
          parser_version: "2.3",
          page_count: 3,
          element_count: 6,
          character_count: 1000,
        },
      });
      workspaceApi.mockImplementation(async (path: string, options) => {
        if (path.endsWith("/reprocess")) {
          expect(options?.method).toBe("POST");
          state = "pending";
          return userStatus();
        }
        if (path.endsWith("/ingestion")) return userStatus();
        if (path.includes("/documents?"))
          return {
            items: [{ ...pdf("Evidence"), ingestion_status: state }],
            has_more: false,
          };
        return { id: one, name: "Workspace", role };
      });
      open();
      fireEvent.click(
        await screen.findByRole("button", {
          name: "Processing details for Evidence",
        }),
      );
      expect(
        await screen.findByText("Previous successful parse remains available"),
      ).toBeTruthy();
      expect(
        screen.getByText(/3 pages · 6 elements · 1000 characters/),
      ).toBeTruthy();
      const button = screen.queryByRole("button", { name: "Reprocess" });
      if (role === "viewer") {
        expect(button).toBeNull();
      } else {
        fireEvent.click(button!);
        await waitFor(() =>
          expect(
            workspaceApi.mock.calls.some(([path]) =>
              path.endsWith("/reprocess"),
            ),
          ).toBe(true),
        );
        const dialog = within(screen.getByRole("dialog"));
        expect(await dialog.findByText("Queued")).toBeTruthy();
        expect(
          dialog.getByText("Previous successful parse remains available"),
        ).toBeTruthy();
        expect(
          (
            dialog.getByRole("button", {
              name: "Reprocess",
            }) as HTMLButtonElement
          ).disabled,
        ).toBe(true);
      }
    },
  );
});

describe("document chunk inspection", () => {
  const fixed = {
    id: one,
    strategy: "fixed",
    status: "completed",
    chunk_count: 6,
    average_token_count: 42,
    max_token_count: 48,
    failure_message: null,
  };
  const structured = {
    ...fixed,
    id: two,
    strategy: "structure",
    chunk_count: 2,
  };

  function serve(
    role: Role,
    state: { strategies: object[]; index?: { strategies: object[] } },
    oldParse = false,
  ) {
    workspaceApi.mockImplementation(
      async (path: string, options?: { method?: string }) => {
        const workspace = path.split("/")[2];
        const parsedId = workspace === one ? "parse-original" : "parse-other";
        if (path.includes("/documents?"))
          return {
            items: [{ ...pdf("Evidence"), ingestion_status: "parsed" }],
            has_more: false,
          };
        if (path.endsWith("/ingestion"))
          return {
            ingestion_status: oldParse ? "failed" : "parsed",
            latest_job: {
              id: oldParse ? "replacement" : "prior-job",
              parser_name: "pymupdf",
              parser_version: "2.3",
              attempt_count: 1,
              max_attempts: 3,
            },
            parsed: {
              id: parsedId,
              ingestion_job_id: "prior-job",
              parser_name: "pymupdf",
              parser_version: "2.3",
              page_count: 3,
              element_count: 5,
              character_count: 500,
            },
          };
        if (
          path.endsWith("/chunking/reprocess") &&
          options?.method === "POST"
        ) {
          state.strategies = [fixed, { ...structured, status: "pending" }];
          return { parsed_document_id: parsedId, strategies: state.strategies };
        }
        if (
          path.endsWith("/indexing/reprocess") &&
          options?.method === "POST" &&
          state.index
        ) {
          return {
            parsed_document_id: parsedId,
            enabled: true,
            indexed: false,
            strategies: state.index.strategies,
          };
        }
        if (path.endsWith("/indexing"))
          return {
            parsed_document_id: parsedId,
            enabled: Boolean(state.index),
            indexed: false,
            strategies: state.index?.strategies ?? [],
          };
        if (path.endsWith("/chunking"))
          return { parsed_document_id: parsedId, strategies: state.strategies };
        if (path.includes("/chunks?")) {
          const page = new URL(path, "http://localhost").searchParams.get(
            "page",
          );
          return {
            parsed_document_id: parsedId,
            total: 6,
            page_size: 5,
            items: [
              {
                id: "chunk-" + page,
                ordinal: page === "1" ? 1 : 6,
                text:
                  (workspace === one ? "Workspace one" : "Workspace two") +
                  " text on page " +
                  page,
                token_count: 44,
                page_numbers: [1, 2],
                section_path: ["Method", "Sampling"],
                mapping_quality: "approximate",
              },
            ],
          };
        }
        return { id: workspace, name: "Workspace", role };
      },
    );
  }

  async function openDetails() {
    fireEvent.click(
      await screen.findByRole("button", {
        name: "Processing details for Evidence",
      }),
    );
    return within(await screen.findByRole("dialog"));
  }

  it("renders chunking and indexing for the same parsed version with distinct keys", async () => {
    const errors = vi.spyOn(console, "error");
    try {
      serve("viewer", { strategies: [fixed, structured] });
      open();
      const dialog = await openDetails();
      expect(await dialog.findByLabelText("Inspect chunks")).toBeTruthy();
      expect(await dialog.findByText("Vector indexing")).toBeTruthy();
      expect(errors.mock.calls.flat().join(" ")).not.toContain("same key");
    } finally {
      errors.mockRestore();
    }
  });

  it("shows two strategies and paginates scoped text with tokens, pages and provenance", async () => {
    serve("viewer", { strategies: [fixed, structured] });
    const library = open();
    let dialog = await openDetails();
    expect(
      await dialog.findByText("6 chunks · 42 average tokens · 48 max tokens"),
    ).toBeTruthy();
    const selector = dialog.getByLabelText("Inspect chunks");
    expect(
      within(selector).getByRole("option", { name: "Structure-aware" }),
    ).toBeTruthy();
    fireEvent.change(selector, { target: { value: one } });
    expect(
      await dialog.findByText("Workspace one text on page 1"),
    ).toBeTruthy();
    expect(dialog.getByText("Chunk 1 · 44 tokens")).toBeTruthy();
    expect(dialog.getByText("Pages 1, 2")).toBeTruthy();
    expect(dialog.getByText("Method / Sampling")).toBeTruthy();
    expect(dialog.getByText("Source mapping approximate")).toBeTruthy();
    fireEvent.click(dialog.getByRole("button", { name: "Next page" }));
    expect(
      await dialog.findByText("Workspace one text on page 2"),
    ).toBeTruthy();
    expect(dialog.getByText("Page 2 of 2")).toBeTruthy();
    library.switchWorkspace(two);
    dialog = await openDetails();
    expect(
      await dialog.findByText("6 chunks · 42 average tokens · 48 max tokens"),
    ).toBeTruthy();
    expect(dialog.queryByText(/Workspace one text/)).toBeNull();
    fireEvent.change(dialog.getByLabelText("Inspect chunks"), {
      target: { value: one },
    });
    expect(
      await dialog.findByText("Workspace two text on page 1"),
    ).toBeTruthy();
    expect(dialog.queryByText(/Workspace one text/)).toBeNull();
  });

  it.each(["viewer", "editor", "owner"] as const)(
    "%s sees a failed strategy for the previous active parse with the appropriate retry permission",
    async (role) => {
      serve(
        role,
        {
          strategies: [
            fixed,
            {
              ...structured,
              status: "failed",
              failure_message: "The local tokenizer is unavailable.",
            },
          ],
        },
        true,
      );
      open();
      const dialog = await openDetails();
      expect(
        await dialog.findByText("The local tokenizer is unavailable."),
      ).toBeTruthy();
      expect(
        dialog.getByText("Previous successful parse remains available"),
      ).toBeTruthy();
      const retry = dialog.queryByRole("button", {
        name: "Retry chunk generation",
      });
      if (role === "viewer") {
        expect(retry).toBeNull();
      } else {
        expect(retry).toBeTruthy();
        fireEvent.click(retry!);
        expect(await dialog.findByText("Queued")).toBeTruthy();
        expect(
          workspaceApi.mock.calls.some(
            ([path, options]) =>
              path.endsWith("/chunking/reprocess") &&
              options?.method === "POST",
          ),
        ).toBe(true);
      }
    },
  );

  it("polls active chunk work and stops after both default sets are complete", async () => {
    focusManager.setFocused(true);
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
    const state = {
      strategies: [fixed, { ...structured, status: "processing" }],
    };
    serve("viewer", state);
    open();
    const dialog = await openDetails();
    expect(await dialog.findByText("Generating")).toBeTruthy();
    state.strategies = [fixed, structured];
    await act(async () => {
      await vi.advanceTimersByTimeAsync(INGESTION_POLL_MS);
    });
    expect(
      await dialog.findByText("2 chunks · 42 average tokens · 48 max tokens"),
    ).toBeTruthy();
    const calls = () =>
      workspaceApi.mock.calls.filter(([path]) => path.endsWith("/chunking"))
        .length;
    const settled = calls();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(INGESTION_POLL_MS * 2);
    });
    expect(calls()).toBe(settled);
  });
  it.each(["viewer", "editor"] as const)(
    "shows failed vector indexing with %s retry access",
    async (role) => {
      const base = {
        model: "BAAI/bge-small-en-v1.5",
        revision: "5c38ec7c405ec4b4",
        dimensions: 384,
        expected_chunk_count: 5,
        embedded_chunk_count: 5,
        cache_hit_count: 3,
        completed_at: null,
        chunk_status: "completed",
      };
      const indexed = {
        ...base,
        strategy: "fixed",
        status: "completed",
        failure_message: null,
      };
      const failed = {
        ...base,
        strategy: "structure",
        status: "failed",
        failure_message: "The pinned embedding model is unavailable.",
      };
      const state = {
        strategies: [fixed, structured],
        index: { strategies: [indexed, failed] },
      };
      serve(role, state);
      open();
      const dialog = await openDetails();
      expect(
        await dialog.findByText("The pinned embedding model is unavailable."),
      ).toBeTruthy();
      expect(
        dialog.getByText("5 of 5 chunks embedded · 3 cache hits"),
      ).toBeTruthy();
      expect(dialog.getByText("Fixed-size embeddings")).toBeTruthy();
      expect(dialog.getByText("Structure-aware embeddings")).toBeTruthy();
      const retry = dialog.queryByRole("button", {
        name: "Retry vector indexing",
      });
      if (role === "viewer") {
        expect(retry).toBeNull();
        return;
      }
      state.index.strategies = [
        indexed,
        { ...failed, status: "pending", failure_message: null },
      ];
      fireEvent.click(retry!);
      expect(await dialog.findByText("Queued")).toBeTruthy();
      expect(
        workspaceApi.mock.calls.some(
          ([path, options]) =>
            path.endsWith("/indexing/reprocess") && options?.method === "POST",
        ),
      ).toBe(true);
    },
  );
  it("polls active vector indexing only until it completes", async () => {
    focusManager.setFocused(true);
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
    const pending = {
      strategy: "fixed",
      status: "processing",
      chunk_status: "completed",
      model: "BAAI/bge-small-en-v1.5",
      revision: "5c38ec7c",
      dimensions: 384,
      expected_chunk_count: 1,
      embedded_chunk_count: 0,
      cache_hit_count: 0,
      completed_at: null,
      failure_message: null,
    };
    const state = {
      strategies: [fixed, structured],
      index: { strategies: [pending] },
    };
    serve("viewer", state);
    open();
    const dialog = await openDetails();
    expect(await dialog.findByText("Generating embeddings")).toBeTruthy();
    state.index.strategies = [
      { ...pending, status: "completed", embedded_chunk_count: 1 },
    ];
    await act(async () => {
      await vi.advanceTimersByTimeAsync(INGESTION_POLL_MS);
    });
    expect(await dialog.findByText("Indexed")).toBeTruthy();
    const requests = () =>
      workspaceApi.mock.calls.filter(([url]) => url.endsWith("/indexing"))
        .length;
    const completed = requests();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(INGESTION_POLL_MS * 2);
    });
    expect(requests()).toBe(completed);
  });
});
