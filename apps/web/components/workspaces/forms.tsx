"use client";

import type { ComponentProps } from "react";
import { cn } from "@/lib/utils";
import { displayError } from "@/lib/workspaces";

export function Button({ className, ...props }: ComponentProps<"button">) {
  return (
    <button
      className={cn(
        "inline-flex min-h-10 items-center justify-center rounded-md border px-3 py-2 text-sm font-medium hover:bg-background focus-visible:outline-2 focus-visible:outline-primary disabled:opacity-60",
        className,
      )}
      {...props}
    />
  );
}

export const primary =
  "border-primary bg-primary text-primary-foreground hover:bg-primary/90";
export const field =
  "block w-full rounded-md border bg-card px-3 py-2 focus-visible:outline-2 focus-visible:outline-primary";

export function Feedback({ error }: { error: Error | null }) {
  return (
    error && (
      <p role="alert" className="text-sm text-red-900">
        {displayError(error)}
      </p>
    )
  );
}

export function WorkspaceFields({
  name = "",
  description = "",
}: {
  name?: string;
  description?: string;
}) {
  return (
    <>
      <label className="block space-y-2 text-sm font-medium">
        <span>Name</span>
        <input
          name="name"
          required
          maxLength={100}
          className={field}
          defaultValue={name}
        />
      </label>
      <label className="block space-y-2 text-sm font-medium">
        <span>
          Description{" "}
          <span className="font-normal text-muted-foreground">(optional)</span>
        </span>
        <textarea
          name="description"
          maxLength={1000}
          rows={3}
          className={field}
          defaultValue={description}
        />
      </label>
    </>
  );
}
