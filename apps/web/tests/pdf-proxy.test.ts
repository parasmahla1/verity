import { NextRequest } from "next/server";
import { expect, it, vi } from "vitest";

import { GET, HEAD } from "@/app/api/verity/[...path]/route";

const { download } = vi.hoisted(() => ({ download: vi.fn() }));
vi.mock("@/lib/server-api", () => ({
  authenticatedDownload: download,
}));
vi.mock("@/lib/clerk-config", () => ({
  webOrigin: () => "http://localhost",
}));

const id = "2939d846-2bd9-49f6-8cc9-b81ef839a7ff";
const parts = ["workspaces", id, "documents", id, "content"];
const context = { params: Promise.resolve({ path: parts }) };

it("forwards PDF range validators and preserves a private partial response", async () => {
  download.mockResolvedValueOnce(
    new Response("cd", {
      status: 206,
      headers: {
        "Content-Range": "bytes 2-3/6",
        "Content-Length": "2",
        "Content-Type": "application/pdf",
        "Content-Disposition": "inline",
        "Accept-Ranges": "bytes",
        ETag: '"current"',
        "Cache-Control": "public",
        "Set-Cookie": "ignored",
      },
    }),
  );
  const incoming = new NextRequest(
    "http://localhost/api/verity/" + parts.join("/"),
    {
      headers: {
        Range: "bytes=2-3",
        "If-Range": '"current"',
        Authorization: "ignored",
      },
    },
  );
  const output = await GET(incoming, context);
  expect(output.status).toBe(206);
  expect(await output.text()).toBe("cd");
  expect(output.headers.get("content-range")).toBe("bytes 2-3/6");
  expect(output.headers.get("cache-control")).toBe("private, no-store");
  expect(output.headers.get("set-cookie")).toBeNull();
  const [path, method, signal, headers] = download.mock.calls.at(-1)!;
  expect(path).toBe("/api/v1/" + parts.join("/"));
  expect(method).toBe("GET");
  expect(signal).toBe(incoming.signal);
  expect(Object.fromEntries(headers)).toEqual({
    range: "bytes=2-3",
    "if-range": '"current"',
  });
});

it("preserves an unsatisfiable range and passes an empty HEAD response", async () => {
  download.mockResolvedValueOnce(
    new Response(null, {
      status: 416,
      headers: { "Content-Range": "bytes */6" },
    }),
  );
  const reply = await GET(
    new NextRequest("http://localhost/api/verity/" + parts.join("/")),
    context,
  );
  expect(reply.status).toBe(416);
  expect(reply.headers.get("content-range")).toBe("bytes */6");
  download.mockResolvedValueOnce(
    new Response(null, { headers: { "Content-Length": "6" } }),
  );
  const head = await HEAD(
    new NextRequest("http://localhost/api/verity/" + parts.join("/"), {
      method: "HEAD",
    }),
    context,
  );
  expect(head.headers.get("content-length")).toBe("6");
  expect(await head.text()).toBe("");
});
