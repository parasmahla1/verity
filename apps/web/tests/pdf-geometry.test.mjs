import { strict as assert } from "node:assert";
import { readFile } from "node:fs/promises";
import { join } from "node:path";
import { test } from "node:test";
import { getDocument } from "pdfjs-dist/legacy/build/pdf.mjs";

import { overlayBox } from "../lib/pdf-geometry.ts";

function rotationFixture(rotation) {
  const objects = [
    "<< /Type /Catalog /Pages 2 0 R >>",
    "<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
    `<< /Type /Page /Parent 2 0 R /MediaBox [20 30 620 830] /CropBox [45 70 570 780] /Rotate ${rotation} >>`,
  ];
  let text = "%PDF-1.4\n";
  const offsets = objects.map((object, index) => {
    const offset = text.length;
    text += `${index + 1} 0 obj\n${object}\nendobj\n`;
    return offset;
  });
  const xref = text.length;
  text += "xref\n0 4\n0000000000 65535 f \n";
  text += offsets
    .map((value) => `${String(value).padStart(10, "0")} 00000 n \n`)
    .join("");
  text += `trailer\n<< /Size 4 /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
  return new TextEncoder().encode(text);
}

for (const [rotation, left, top, width, height] of [
  [0, 10, 20, 100, 15],
  [90, 675, 10, 15, 100],
  [180, 415, 675, 100, 15],
  [270, 20, 415, 15, 100],
]) {
  test(`PDF.js aligns a cropped PDF with nonzero origin at ${rotation} degrees`, async () => {
    const task = getDocument({ data: rotationFixture(rotation) });
    try {
      const pdf = await task.promise;
      const page = await pdf.getPage(1);
      assert.deepEqual(page.view, [45, 70, 570, 780]);
      const source = { width: 525, height: 710, rotation };
      const box = { bounding_box: [10, 20, 110, 35] };
      for (const zoom of [0.75, 1, 2]) {
        const viewport = page.getViewport({ scale: zoom });
        const expected = Object.fromEntries(
          Object.entries({ left, top, width, height }).map(([key, value]) => [
            key,
            value * zoom,
          ]),
        );
        assert.deepEqual(
          overlayBox(box, source, page.view, viewport),
          expected,
        );
        assert.equal(
          overlayBox(
            { bounding_box: [0, Number.NaN, 5, 5] },
            source,
            page.view,
            viewport,
          ),
          null,
        );
        assert.equal(
          overlayBox(box, { ...source, height: 2 }, page.view, viewport),
          null,
        );
      }
    } finally {
      await task.destroy();
    }
  });
}

const directory = process.env.VERITY_CITATION_FIXTURE;
test(
  "PyMuPDF source boxes contain PDF.js text positions at three zoom levels",
  { skip: !directory },
  async () => {
    const data = new Uint8Array(
      await readFile(join(directory, "evidence.pdf")),
    );
    const report = JSON.parse(
      await readFile(join(directory, "localization.json"), "utf8"),
    );
    const task = getDocument({ data, useSystemFonts: true });
    const started = performance.now();
    try {
      const pdf = await task.promise;
      const loadMs = performance.now() - started;
      let checked = 0;
      let projectionMs = 0;
      for (const { text, page: geometry } of report.geometry) {
        const page = await pdf.getPage(geometry.page_number);
        const content = await page.getTextContent();
        const item = content.items.find((span) => span.str === text);
        assert.ok(item, text);
        for (const zoom of [0.75, 1, 2]) {
          const viewport = page.getViewport({ scale: zoom });
          const start = performance.now();
          const result = overlayBox(
            geometry.regions[0],
            geometry,
            page.view,
            viewport,
          );
          projectionMs += performance.now() - start;
          assert.ok(result);
          const [x, y] = viewport.convertToViewportPoint(
            item.transform[4],
            item.transform[5],
          );
          assert.ok(
            x >= result.left - 0.15 && x <= result.left + result.width + 0.15,
          );
          assert.ok(
            y >= result.top - 0.15 && y <= result.top + result.height + 0.15,
          );
          checked++;
        }
      }
      assert.equal(checked, 12);
      console.log(
        `PDF.js fixture load ${loadMs.toFixed(1)} ms, ${checked} overlay projections in ${projectionMs.toFixed(2)} ms`,
      );
    } finally {
      await task.destroy();
    }
  },
);
