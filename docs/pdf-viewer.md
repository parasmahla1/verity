# Private PDF viewer

Open **Preview** in Documents or select an inline citation in Research. Both use the same PDF.js viewer. Research keeps conversations and their retrieval traces available alongside the evidence panel. The viewer renders one canvas at a time, supports page jumps and zoom, and reuses an open PDF when switching citations within that document. It releases outdated render tasks and workers when switching documents.

## Authenticated content

`GET` and `HEAD` on `/api/v1/workspaces/{workspace_id}/documents/{document_id}/content` read the verified original from private S3-compatible storage. The same-origin proxy obtains the Clerk token on the server and forwards the permitted Range and If-Range headers. The browser receives an inline PDF with private, no-store caching, a strong ETag, and `Accept-Ranges: bytes`. The attachment endpoint remains available.

The content route supports explicit, open-ended, and suffix ranges. Each correctly framed partial response is `206` with a verified length and Content-Range. Malformed, unsatisfiable, and multiple ranges return `416` with `bytes */size`. HEAD ignores Range and returns full representation metadata. A mismatching If-Range validator selects the full representation. MinIO streams the requested bytes with the existing storage timeouts and the service closes the response on completion or cancellation.

New content requests check current membership. The open viewer also rechecks access while active, and clears the document when it receives an access error. Previously delivered bytes may remain on the recipient's device.

## Coordinates and rendering

PyMuPDF supplies unrotated coordinates with a top-left origin relative to the crop box, x increasing right and y increasing down in PDF points. Docling regions use that canonical representation and carry their recorded precision. The projection uses PDF.js's effective crop rectangle `[left, bottom, right, top]` to map each corner to `(left + x, top - y)`. PDF.js applies rotation and zoom exactly once. The overlay uses CSS viewport pixels. Device pixel ratio affects the canvas backing resolution. A dimension or rotation mismatch suppresses geometry for that page.

Exact boxes use a translucent fill. Approximate regions use a dashed outline and a matching description. Page-only evidence navigates without an overlay. The canvas has bounded dimensions and pixel count. The viewer displays page pixels and disables interactive annotation rendering and XFA. It loads no external fonts, workers, or attachment URLs.

PDF.js 6.5.438 and its worker come from the same locked dependency. The development and production scripts copy the worker to a versioned local public path. The client loads the rendering library on demand. [PDF.js examples](https://mozilla.github.io/pdf.js/examples/) · [PDF.js release notes](https://github.com/mozilla/pdf.js/releases) · [Citation precision](citations.md)
