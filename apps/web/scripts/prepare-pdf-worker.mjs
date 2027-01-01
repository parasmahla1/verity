import { copyFile, mkdir, readFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);
const metadata = JSON.parse(
  await readFile(require.resolve("pdfjs-dist/package.json"), "utf8"),
);
const target = join(
  fileURLToPath(new URL("../public/pdfjs/", import.meta.url)),
  metadata.version,
);
await mkdir(target, { recursive: true });
await copyFile(
  require.resolve("pdfjs-dist/build/pdf.worker.min.mjs"),
  join(target, "pdf.worker.min.mjs"),
);
