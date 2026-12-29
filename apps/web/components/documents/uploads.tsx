"use client";

import { useAuth } from "@clerk/nextjs";
import { useEffect, useRef, useState } from "react";

import { Button, primary } from "@/components/workspaces/forms";
import {
  formatSize,
  uploadMessage,
  uploadPdf,
  validateSelection,
  type UploadConfig,
} from "@/lib/documents";

type Entry = {
  id: number;
  file: File;
  state:
    "pending" | "uploading" | "uploaded" | "failed" | "cancelled" | "invalid";
  message?: string;
  progress?: number;
};

export function DocumentUploads({
  workspaceId,
  config,
  refresh,
}: {
  workspaceId: string;
  config: UploadConfig;
  refresh: () => Promise<void>;
}) {
  const { getToken } = useAuth();
  const [entries, setEntries] = useState<Entry[]>([]);
  const [working, setWorking] = useState(false);
  const batch = useRef<Map<number, AbortController> | null>(null);
  const nextId = useRef(0);

  useEffect(
    () => () => {
      batch.current?.forEach((controller) => controller.abort());
    },
    [],
  );

  function add(files: FileList | null) {
    if (!files?.length || batch.current) return;
    const selected = Array.from(files, (file): Entry => {
      const message = validateSelection(file, config.maxSize);
      return {
        id: nextId.current++,
        file,
        state: message ? "invalid" : "pending",
        message,
      };
    });
    setEntries((current) => [...current, ...selected]);
  }

  function update(id: number, changes: Partial<Entry>) {
    setEntries((current) =>
      current.map((entry) =>
        entry.id === id ? { ...entry, ...changes } : entry,
      ),
    );
  }

  async function run(selected: Entry[]) {
    if (batch.current || !selected.length) return;
    const controllers = new Map(
      selected.map((entry) => [entry.id, new AbortController()]),
    );
    batch.current = controllers;
    setWorking(true);
    const pending = selected.slice();
    for (const entry of selected)
      update(entry.id, {
        state: "pending",
        progress: undefined,
        message: undefined,
      });

    async function worker() {
      for (let entry = pending.shift(); entry; entry = pending.shift()) {
        const { id, file } = entry;
        const signal = controllers.get(id)!.signal;
        try {
          signal.throwIfAborted();
          update(id, { state: "uploading" });
          const token = await getToken();
          if (!token) throw new Error("Sign in to continue the upload.");
          await uploadPdf(
            `${config.apiOrigin}/api/v1/workspaces/${workspaceId}/documents`,
            file,
            token,
            signal,
            (progress) => update(id, { progress }),
          );
          update(id, { state: "uploaded", message: "Uploaded" });
        } catch (error) {
          update(
            id,
            signal.aborted
              ? {
                  state: "cancelled",
                  message: "Cancelled here. Check the library before retrying.",
                }
              : { state: "failed", message: uploadMessage(error) },
          );
        } finally {
          controllers.delete(id);
          if (!signal.aborted) await refresh();
        }
      }
    }

    try {
      await Promise.all(
        Array.from(
          { length: Math.min(config.concurrency, selected.length) },
          worker,
        ),
      );
      await refresh();
    } finally {
      batch.current = null;
      setWorking(false);
    }
  }

  return (
    <section
      aria-label="Upload documents"
      className="space-y-3 rounded-lg border bg-card p-4"
    >
      <div
        className="space-y-2 rounded-md border border-dashed p-4"
        onDragOver={(event) => event.preventDefault()}
        onDrop={(event) => {
          event.preventDefault();
          add(event.dataTransfer.files);
        }}
      >
        <label className="block font-medium" htmlFor="document-files">
          Choose PDFs or drop them here
        </label>
        <input
          id="document-files"
          type="file"
          accept=".pdf,application/pdf"
          multiple
          disabled={working}
          onChange={(event) => {
            add(event.currentTarget.files);
            event.currentTarget.value = "";
          }}
          className="max-w-full text-sm file:mr-3 file:rounded-md file:border file:bg-background file:px-3 file:py-2"
        />
        <p className="text-sm text-muted-foreground">
          Up to {formatSize(config.maxSize)} per PDF.
        </p>
      </div>
      {entries.length > 0 && (
        <ul aria-label="Selected files" className="divide-y">
          {entries.map((entry) => (
            <li
              key={entry.id}
              className="flex flex-wrap items-center gap-3 py-2 text-sm"
            >
              <span className="min-w-0 flex-1 break-all">
                {entry.file.name}
              </span>
              <span
                role={
                  entry.state === "failed" || entry.state === "invalid"
                    ? "alert"
                    : "status"
                }
              >
                {entry.message ||
                  (entry.state === "uploading"
                    ? entry.progress === 100
                      ? "Saving…"
                      : "Uploading…"
                    : "Waiting")}
              </span>
              {entry.state === "uploading" && entry.progress !== undefined && (
                <progress
                  max={100}
                  value={entry.progress}
                  aria-label={`Transfer progress for ${entry.file.name}`}
                  className="w-20"
                />
              )}
              {working &&
                (entry.state === "uploading" || entry.state === "pending") && (
                  <Button onClick={() => batch.current?.get(entry.id)?.abort()}>
                    Cancel
                  </Button>
                )}
              {!working &&
                (entry.state === "cancelled" || entry.state === "failed") && (
                  <Button onClick={() => void run([entry])}>Retry</Button>
                )}
              {!working && (
                <Button
                  aria-label={`Remove ${entry.file.name} from the upload list`}
                  onClick={() =>
                    setEntries((current) =>
                      current.filter((item) => item.id !== entry.id),
                    )
                  }
                >
                  Remove
                </Button>
              )}
            </li>
          ))}
        </ul>
      )}
      {entries.some((entry) => entry.state === "pending") && (
        <Button
          className={primary}
          disabled={working}
          onClick={() =>
            void run(entries.filter((entry) => entry.state === "pending"))
          }
        >
          Upload selected PDFs
        </Button>
      )}
    </section>
  );
}
