"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import type {
  PDFDocumentLoadingTask,
  PDFDocumentProxy,
  RenderTask,
} from "pdfjs-dist";

import { Button } from "@/components/workspaces/forms";
import {
  overlayBox,
  precisionLabels,
  type CitationPage,
} from "@/lib/pdf-geometry";

const MAX_CANVAS_PIXELS = 8_000_000;

type Target = {
  key: string;
  pages: CitationPage[];
};

type Props = {
  title: string;
  contentUrl: string;
  downloadUrl: string;
  close: () => void;
  target?: Target;
};

export function PdfViewer(props: Props) {
  return <DocumentView key={props.contentUrl} {...props} />;
}

function DocumentView({
  title,
  contentUrl,
  downloadUrl,
  close,
  target,
}: Props) {
  const [pdf, setPdf] = useState<PDFDocumentProxy | null>(null);
  const [loadError, setLoadError] = useState(false);
  const [navigation, setNavigation] = useState({ key: "", page: 1 });
  const [zoom, setZoom] = useState<number | "fit">("fit");
  const [effectiveScale, setEffectiveScale] = useState(1);
  const key = target?.key ?? "";
  const page =
    navigation.key === key
      ? navigation.page
      : (target?.pages[0]?.page_number ?? 1);
  const geometry = target?.pages.find((item) => item.page_number === page);
  const pathname = contentUrl;
  useEffect(() => {
    let active = true;
    let loading: PDFDocumentLoadingTask | undefined;
    const access = new AbortController();
    let checking = false;
    async function recheck() {
      if (!active || checking) return;
      checking = true;
      try {
        const response = await fetch(pathname, {
          method: "HEAD",
          cache: "no-store",
          signal: access.signal,
        });
        if (!response.ok && active) {
          active = false;
          setPdf(null);
          setLoadError(true);
          void loading?.destroy().catch(() => {});
          loading = undefined;
        }
      } catch {
        // An interrupted network check will be retried while the viewer is open.
      } finally {
        checking = false;
      }
    }
    const timer = window.setInterval(() => void recheck(), 15_000);
    const focus = () => void recheck();
    window.addEventListener("focus", focus);
    async function open() {
      try {
        const library = await import("pdfjs-dist");
        if (!active) return;
        library.GlobalWorkerOptions.workerSrc = `/pdfjs/${library.version}/pdf.worker.min.mjs`;
        loading = library.getDocument({
          url: pathname,
          rangeChunkSize: 65_536,
          disableStream: true,
          disableAutoFetch: true,
          enableXfa: false,
          useWasm: false,
          useSystemFonts: true,
          maxImageSize: 16_000_000,
          canvasMaxAreaInBytes: 32_000_000,
        });
        const document = await loading.promise;
        if (active) setPdf(document);
      } catch {
        if (active) setLoadError(true);
      }
    }
    void open();
    return () => {
      active = false;
      access.abort();
      window.clearInterval(timer);
      window.removeEventListener("focus", focus);
      void loading?.destroy().catch(() => {});
    };
  }, [pathname]);

  function go(value: number) {
    if (
      Number.isInteger(value) &&
      value >= 1 &&
      value <= (pdf?.numPages ?? 0)
    ) {
      setNavigation({ key, page: value });
    }
  }

  return (
    <section
      className="min-w-0 space-y-3 rounded-lg border bg-card p-3"
      aria-label="PDF viewer"
    >
      <div className="flex items-start justify-between gap-2">
        <h2 className="min-w-0 break-words text-sm font-semibold">{title}</h2>
        <Button onClick={close}>Close PDF</Button>
      </div>
      {loadError && (
        <p role="alert">
          This PDF could not be opened. It may be unavailable or unsupported.
        </p>
      )}
      {!loadError && !pdf && <p role="status">Loading PDF…</p>}
      {pdf && (
        <>
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <Button onClick={() => go(page - 1)} disabled={page <= 1}>
              Previous page
            </Button>
            <Button
              onClick={() => go(page + 1)}
              disabled={page >= pdf.numPages}
            >
              Next page
            </Button>
            <form
              key={`${key}:${page}`}
              className="flex items-center gap-1"
              onSubmit={(event: FormEvent<HTMLFormElement>) => {
                event.preventDefault();
                go(Number(new FormData(event.currentTarget).get("page")));
              }}
            >
              <input
                aria-label="Go to PDF page"
                name="page"
                type="number"
                min={1}
                max={pdf.numPages}
                defaultValue={page}
                className="w-14 rounded border bg-background px-1"
              />
              <span aria-label="Total pages">/ {pdf.numPages}</span>
              <Button type="submit">Go</Button>
            </form>
            <Button
              onClick={() =>
                setZoom(
                  Math.max(
                    Math.min(0.05, effectiveScale),
                    effectiveScale / 1.25,
                  ),
                )
              }
              disabled={zoom === 0.05}
            >
              Zoom out
            </Button>
            <Button
              onClick={() => setZoom(Math.min(3, effectiveScale * 1.25))}
              disabled={zoom === 3}
            >
              Zoom in
            </Button>
            <Button onClick={() => setZoom("fit")} disabled={zoom === "fit"}>
              Fit width
            </Button>
            <a href={downloadUrl} className="underline">
              Download PDF
            </a>
          </div>
          {!!target && target.pages.length > 1 && (
            <nav aria-label="Cited PDF pages" className="flex flex-wrap gap-2">
              {target.pages.map(({ page_number }) => (
                <Button
                  key={page_number}
                  onClick={() => go(page_number)}
                  aria-current={page === page_number ? "page" : undefined}
                >
                  Cited page {page_number}
                </Button>
              ))}
            </nav>
          )}
          {geometry && (
            <p className="text-sm">{precisionLabels[geometry.precision]}</p>
          )}
          <PdfPage
            key={page}
            pdf={pdf}
            page={page}
            zoom={zoom}
            onScale={setEffectiveScale}
            geometry={geometry}
          />
        </>
      )}
    </section>
  );
}

function PdfPage({
  pdf,
  page,
  zoom,
  onScale,
  geometry,
}: {
  pdf: PDFDocumentProxy;
  page: number;
  zoom: number | "fit";
  onScale: (value: number) => void;
  geometry?: CitationPage;
}) {
  const container = useRef<HTMLDivElement>(null);
  const image = useRef<HTMLDivElement>(null);
  const firstHighlight = useRef<HTMLSpanElement>(null);
  const [available, setAvailable] = useState(600);
  const [drawing, setDrawing] = useState<{
    viewport: ReturnType<
      Awaited<ReturnType<PDFDocumentProxy["getPage"]>>["getViewport"]
    >;
    view: number[];
    width: number;
    zoom: typeof zoom;
  } | null>(null);
  const [error, setError] = useState<{
    width: number;
    zoom: typeof zoom;
  } | null>(null);
  const frame =
    drawing?.zoom === zoom && drawing.width === available ? drawing : null;
  const failed = error?.zoom === zoom && error.width === available;
  useEffect(() => {
    const node = container.current;
    if (!node) return;
    let frame = 0;
    const observer = new ResizeObserver(() => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() =>
        setAvailable(Math.max(1, node.clientWidth)),
      );
    });
    observer.observe(node);
    return () => {
      observer.disconnect();
      cancelAnimationFrame(frame);
    };
  }, []);
  useEffect(() => {
    const node = image.current;
    if (!node) return;
    let active = true;
    let task: RenderTask | undefined;
    const canvas = document.createElement("canvas");
    canvas.style.display = "block";
    canvas.setAttribute("role", "img");
    canvas.setAttribute("aria-label", `PDF page ${page}`);
    async function render() {
      try {
        const original = await pdf.getPage(page);
        if (!active) return;
        const unit = original.getViewport({ scale: 1 });
        const scale = Math.min(
          zoom === "fit" ? available / unit.width : zoom,
          2400 / Math.max(unit.width, unit.height),
        );
        if (!Number.isFinite(scale) || scale <= 0)
          throw new Error("Invalid PDF page dimensions");
        const viewport = original.getViewport({ scale });
        const ratio = Math.min(
          window.devicePixelRatio || 1,
          2,
          Math.sqrt(MAX_CANVAS_PIXELS / (viewport.width * viewport.height)),
        );
        canvas.width = Math.max(1, Math.floor(viewport.width * ratio));
        canvas.height = Math.max(1, Math.floor(viewport.height * ratio));
        canvas.style.width = `${viewport.width}px`;
        canvas.style.height = `${viewport.height}px`;
        task = original.render({
          canvas,
          viewport,
          transform: [
            canvas.width / viewport.width,
            0,
            0,
            canvas.height / viewport.height,
            0,
            0,
          ],
          annotationMode: 0,
        });
        await task.promise;
        if (active) {
          node?.replaceChildren(canvas);
          onScale(scale);
          setDrawing({ viewport, view: original.view, width: available, zoom });
        }
      } catch {
        if (active) setError({ width: available, zoom });
      }
    }
    void render();
    return () => {
      active = false;
      task?.cancel();
      if (task)
        void task.promise
          .catch(() => {})
          .finally(() => {
            canvas.width = 0;
            canvas.height = 0;
          });
      canvas.remove();
    };
  }, [available, onScale, page, pdf, zoom]);

  const boxes =
    frame && geometry
      ? geometry.regions.flatMap((region) => {
          const style = overlayBox(
            region,
            geometry,
            frame.view,
            frame.viewport,
          );
          return style
            ? [{ style, exact: region.mapping_quality === "exact" }]
            : [];
        })
      : [];

  useEffect(() => {
    const viewport = container.current;
    const highlight = firstHighlight.current;
    if (!frame || !geometry || !viewport || !highlight) return;
    const visible = viewport.getBoundingClientRect();
    const bounds = highlight.getBoundingClientRect();
    if (bounds.top < visible.top || bounds.bottom > visible.bottom) {
      viewport.scrollTop +=
        bounds.top - visible.top - viewport.clientHeight / 4;
    }
    if (bounds.left < visible.left || bounds.right > visible.right) {
      viewport.scrollLeft +=
        bounds.left - visible.left - viewport.clientWidth / 4;
    }
  }, [frame, geometry]);

  return (
    <div
      ref={container}
      className="max-h-[65dvh] overflow-auto rounded bg-muted/60"
    >
      {failed && (
        <p role="alert" className="p-2">
          This PDF page could not be rendered.
        </p>
      )}
      {!failed && !frame && (
        <p role="status" className="p-2">
          Rendering page {page}…
        </p>
      )}
      {frame &&
        !!geometry?.regions.length &&
        boxes.length !== geometry.regions.length && (
          <p role="status" className="p-2 text-sm">
            Some highlights are unavailable for this page.
          </p>
        )}
      <div className="relative w-fit bg-white">
        <div ref={image} />
        {boxes.map(({ style, exact }, index) => (
          <span
            key={index}
            ref={index === 0 ? firstHighlight : undefined}
            aria-hidden="true"
            style={style}
            className={`pointer-events-none absolute ${exact ? "bg-amber-300/40" : "border-2 border-dashed border-teal-700 bg-teal-100/20"}`}
          />
        ))}
      </div>
    </div>
  );
}
