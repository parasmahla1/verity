import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { PdfViewer } from "@/components/pdf/viewer";
import type { CitationPage } from "@/lib/pdf-geometry";

const library = vi.hoisted(() => ({
  getDocument: vi.fn(),
  GlobalWorkerOptions: { workerSrc: "" },
  version: "fixture",
}));
vi.mock("pdfjs-dist", () => library);

const viewport = (scale: number) => ({
  width: 200 * scale,
  height: 300 * scale,
  rotation: 0,
  convertToViewportPoint: (x: number, y: number) => [
    x * scale,
    (300 - y) * scale,
  ],
});

function fakeDocument() {
  const renderPage = vi.fn(() => ({
    promise: Promise.resolve(),
    cancel: vi.fn(),
  }));
  const getPage = vi.fn(async () => ({
    getViewport: ({ scale }: { scale: number }) => viewport(scale),
    view: [0, 0, 200, 300],
    render: renderPage,
  }));
  const destroy = vi.fn(async () => {});
  library.getDocument.mockReturnValue({
    promise: Promise.resolve({ numPages: 3, getPage }),
    destroy,
  });
  return { getPage, destroy, renderPage };
}

const pages: CitationPage[] = [
  {
    page_number: 2,
    precision: "exact_passage",
    width: 200,
    height: 300,
    rotation: 0,
    regions: [{ bounding_box: [20, 20, 100, 40], mapping_quality: "exact" }],
  },
  {
    page_number: 3,
    precision: "approximate_region",
    width: 200,
    height: 300,
    rotation: 0,
    regions: [
      { bounding_box: [20, 20, 100, 40], mapping_quality: "approximate" },
    ],
  },
];
const close = vi.fn();
const props = {
  title: "Source PDF",
  contentUrl: "/protected/content",
  downloadUrl: "/protected/download",
  close,
};

beforeEach(() => {
  library.getDocument.mockReset();
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      disconnect() {}
    },
  );
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("navigates cited pages, zooms, and switches citations without reloading the same PDF", async () => {
  const pdf = fakeDocument();
  const view = render(
    <PdfViewer {...props} target={{ key: "first", pages }} />,
  );
  expect(await screen.findByRole("img", { name: "PDF page 2" })).toBeTruthy();
  expect(screen.getByText("Exact passage")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Cited page 3" }));
  expect(await screen.findByRole("img", { name: "PDF page 3" })).toBeTruthy();
  expect(screen.getByText("Approximate region")).toBeTruthy();
  const count = pdf.renderPage.mock.calls.length;
  fireEvent.click(screen.getByRole("button", { name: "Zoom out" }));
  await waitFor(() =>
    expect(pdf.renderPage.mock.calls.length).toBeGreaterThan(count),
  );
  view.rerender(
    <PdfViewer {...props} target={{ key: "another", pages: [pages[0]] }} />,
  );
  expect(await screen.findByRole("img", { name: "PDF page 2" })).toBeTruthy();
  expect(library.getDocument).toHaveBeenCalledTimes(1);
  view.rerender(<PdfViewer {...props} contentUrl="/other/content" />);
  await waitFor(() => expect(pdf.destroy).toHaveBeenCalled());
  expect(await screen.findByRole("img", { name: "PDF page 1" })).toBeTruthy();
});

it("discards an old document that finishes loading after switching sources", async () => {
  const pdf = fakeDocument();
  let resolveOld!: (value: unknown) => void;
  const destroy = vi.fn(async () => {});
  library.getDocument.mockReturnValueOnce({
    promise: new Promise((resolve) => {
      resolveOld = resolve;
    }),
    destroy,
  });
  const view = render(<PdfViewer {...props} />);
  expect(screen.getByText("Loading PDF…")).toBeTruthy();
  await waitFor(() => expect(library.getDocument).toHaveBeenCalledTimes(1));
  view.rerender(<PdfViewer {...props} contentUrl="/other/content" />);
  expect(await screen.findByRole("img", { name: "PDF page 1" })).toBeTruthy();
  const obsoletePage = vi.fn();
  await act(async () => resolveOld({ numPages: 1, getPage: obsoletePage }));
  expect(destroy).toHaveBeenCalled();
  expect(obsoletePage).not.toHaveBeenCalled();
  expect(pdf.getPage).toHaveBeenCalledWith(1);
});

it("shows a clear error when the PDF cannot be loaded", async () => {
  library.getDocument.mockImplementation(() => ({
    promise: Promise.reject(new Error("private detail")),
    destroy: vi.fn(async () => {}),
  }));
  render(<PdfViewer {...props} />);
  expect((await screen.findByRole("alert")).textContent).toContain(
    "could not be opened",
  );
});
