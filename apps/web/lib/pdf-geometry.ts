export type Precision =
  "exact_passage" | "approximate_region" | "page_only" | "unavailable";

export type SourceBox = {
  bounding_box: [number, number, number, number];
  mapping_quality: "exact" | "approximate";
};

export type CitationPage = {
  page_number: number;
  precision: Precision;
  width: number | null;
  height: number | null;
  rotation: number | null;
  regions: SourceBox[];
};

export type ResolvedCitation = {
  message_id: string;
  evidence_id: string;
  document_id: string;
  document_name: string;
  availability: "available" | "unavailable";
  precision: Precision;
  quote: string | null;
  excerpt: string | null;
  section_path: string[];
  coordinate_system: string;
  pages: CitationPage[];
};

export const precisionLabels: Record<Precision, string> = {
  exact_passage: "Exact passage",
  approximate_region: "Approximate region",
  page_only: "Page only",
  unavailable: "Location unavailable",
};

type Viewport = {
  width: number;
  height: number;
  rotation: number;
  convertToViewportPoint(x: number, y: number): number[];
};

export function overlayBox(
  region: SourceBox,
  geometry: CitationPage,
  view: readonly number[],
  viewport: Viewport,
) {
  const [vx0, vy0, vx1, vy1] = view;
  const [x0, y0, x1, y1] = region.bounding_box;
  const { width, height, rotation } = geometry;
  if (
    view.length !== 4 ||
    width == null ||
    height == null ||
    ![
      ...view,
      x0,
      y0,
      x1,
      y1,
      width,
      height,
      viewport.width,
      viewport.height,
    ].every(Number.isFinite) ||
    width <= 0 ||
    height <= 0 ||
    rotation !== viewport.rotation ||
    Math.abs(vx1 - vx0 - width) > 0.05 ||
    Math.abs(vy1 - vy0 - height) > 0.05 ||
    x0 < 0 ||
    y0 < 0 ||
    x1 > width ||
    y1 > height ||
    x0 >= x1 ||
    y0 >= y1
  )
    return null;
  const corners = [
    viewport.convertToViewportPoint(vx0 + x0, vy1 - y0),
    viewport.convertToViewportPoint(vx0 + x0, vy1 - y1),
    viewport.convertToViewportPoint(vx0 + x1, vy1 - y0),
    viewport.convertToViewportPoint(vx0 + x1, vy1 - y1),
  ];
  if (!corners.flat().every(Number.isFinite)) return null;
  const xs = corners.map(([x]) => x);
  const ys = corners.map(([, y]) => y);
  const left = Math.max(0, Math.min(...xs));
  const top = Math.max(0, Math.min(...ys));
  const right = Math.min(viewport.width, Math.max(...xs));
  const bottom = Math.min(viewport.height, Math.max(...ys));
  return right > left && bottom > top
    ? {
        left,
        top,
        width: right - left,
        height: bottom - top,
      }
    : null;
}
