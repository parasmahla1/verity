"use client";

import { useAuth } from "@clerk/nextjs";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useRef, type FormEvent, type ReactNode } from "react";

import {
  Button,
  Feedback,
  primary,
  WorkspaceFields,
} from "@/components/workspaces/forms";
import { workspaceFields } from "@/lib/workspace-routes";
import { keys, workspaceApi, type Workspace } from "@/lib/workspaces";

export function WorkspaceResource({
  id,
  children,
}: {
  id: string;
  children: (workspace: Workspace, user: string) => ReactNode;
}) {
  const user = useAuth().userId!;
  const result = useQuery({
    queryKey: keys.workspace(user, id),
    queryFn: ({ signal }) =>
      workspaceApi<Workspace>(`/workspaces/${id}`, { signal }),
  });
  if (result.isPending) return <p role="status">Loading workspace…</p>;
  if (result.isError)
    return (
      <div className="space-y-4">
        <Feedback error={result.error} />
        <Button onClick={() => void result.refetch()}>Retry</Button>
      </div>
    );
  return children(result.data, user);
}

export function WorkspaceOverview({ id }: { id: string }) {
  return (
    <WorkspaceResource id={id}>
      {(workspace) => (
        <>
          <h1 className="break-words font-serif text-4xl tracking-tight sm:text-5xl">
            {workspace.name}
          </h1>
          {workspace.description && (
            <p className="mt-4 max-w-2xl whitespace-pre-wrap break-words text-muted-foreground">
              {workspace.description}
            </p>
          )}
          <section className="mt-10 border-t pt-6">
            <h2 className="text-lg font-semibold">Documents</h2>
            <Link
              className="mt-2 inline-block text-primary underline"
              href={`/workspaces/${workspace.id}/documents`}
            >
              Open document library
            </Link>
          </section>
        </>
      )}
    </WorkspaceResource>
  );
}

export function WorkspaceSettings({ id }: { id: string }) {
  return (
    <WorkspaceResource id={id}>
      {(workspace, user) =>
        workspace.role === "owner" ? (
          <SettingsForm key={id} workspace={workspace} user={user} />
        ) : (
          <p role="alert">Only the workspace owner can change settings.</p>
        )
      }
    </WorkspaceResource>
  );
}

function SettingsForm({
  workspace,
  user,
}: {
  workspace: Workspace;
  user: string;
}) {
  const cache = useQueryClient();
  const router = useRouter();
  const dialog = useRef<HTMLDialogElement>(null);
  const path = `/workspaces/${workspace.id}` as const;
  const save = useMutation({
    mutationFn: (data: FormData) =>
      workspaceApi<Workspace>(path, {
        method: "PATCH",
        body: workspaceFields(data),
      }),
    onSuccess: (updated) => {
      cache.setQueryData(keys.workspace(user, workspace.id), updated);
      void cache.invalidateQueries({ queryKey: keys.list(user), exact: true });
    },
  });
  const remove = useMutation({
    mutationFn: () => workspaceApi<void>(path, { method: "DELETE" }),
    onSuccess: () => {
      dialog.current?.close();
      cache.removeQueries({ queryKey: keys.workspace(user, workspace.id) });
      void cache.invalidateQueries({ queryKey: keys.list(user), exact: true });
      router.replace("/dashboard");
    },
  });
  function update(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    save.mutate(new FormData(event.currentTarget));
  }

  return (
    <div className="max-w-2xl">
      <h1 className="font-serif text-4xl tracking-tight">Workspace settings</h1>
      <form className="mt-6 space-y-4" onSubmit={update}>
        <WorkspaceFields
          key={workspace.updated_at}
          name={workspace.name}
          description={workspace.description ?? ""}
        />
        <Feedback error={save.error} />
        {save.isSuccess && (
          <p role="status" className="text-sm">
            Settings saved.
          </p>
        )}
        <Button className={primary} disabled={save.isPending}>
          {save.isPending ? "Saving…" : "Save settings"}
        </Button>
      </form>
      <section className="mt-10 space-y-4 border-t pt-6">
        <h2 className="text-lg font-semibold">Delete workspace</h2>
        <p className="text-sm text-muted-foreground">
          Remove all documents and resolve outstanding storage operations before
          deleting this workspace. Deletion removes its memberships and
          invitations.
        </p>
        <Button
          className="text-red-900"
          onClick={() => dialog.current?.showModal()}
        >
          Delete workspace
        </Button>
      </section>
      <dialog
        ref={dialog}
        aria-labelledby="delete-title"
        className="m-auto w-[min(28rem,calc(100%-2rem))] rounded-lg border bg-card p-6 text-card-foreground backdrop:bg-black/40"
      >
        <h2 id="delete-title" className="text-lg font-semibold">
          Delete {workspace.name}?
        </h2>
        <p className="mt-3 text-sm text-muted-foreground">
          This permanently removes the workspace and its memberships and
          invitations.
        </p>
        <div className="mt-4">
          <Feedback error={remove.error} />
        </div>
        <div className="mt-4 flex justify-end gap-3">
          <Button
            disabled={remove.isPending}
            onClick={() => dialog.current?.close()}
          >
            Cancel
          </Button>
          <Button
            className="border-red-800 bg-red-800 text-white hover:bg-red-900"
            disabled={remove.isPending}
            onClick={() => remove.mutate()}
          >
            {remove.isPending ? "Deleting…" : "Delete workspace"}
          </Button>
        </div>
      </dialog>
    </div>
  );
}
