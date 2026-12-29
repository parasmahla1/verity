"use client";

import { useAuth } from "@clerk/nextjs";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import type { FormEvent } from "react";

import { Card } from "@/components/ui/card";
import {
  Button,
  Feedback,
  primary,
  WorkspaceFields,
} from "@/components/workspaces/forms";
import { workspaceFields } from "@/lib/workspace-routes";
import { keys, workspaceApi, type Workspace } from "@/lib/workspaces";

export function Dashboard() {
  const { userId } = useAuth();
  const user = userId!;
  const router = useRouter();
  const cache = useQueryClient();
  const workspaces = useQuery({
    queryKey: keys.list(user),
    queryFn: ({ signal }) =>
      workspaceApi<Workspace[]>("/workspaces", { signal }),
  });
  const creation = useMutation({
    mutationFn: (data: FormData) =>
      workspaceApi<Workspace>("/workspaces", {
        method: "POST",
        body: workspaceFields(data),
      }),
    onSuccess: (workspace) => {
      cache.setQueryData(keys.workspace(user, workspace.id), workspace);
      void cache.invalidateQueries({ queryKey: keys.list(user), exact: true });
      router.push(`/workspaces/${workspace.id}`);
    },
  });

  function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    creation.mutate(new FormData(event.currentTarget));
  }

  return (
    <>
      <h1 className="font-serif text-4xl tracking-tight sm:text-5xl">
        Workspaces
      </h1>
      <div className="mt-8 grid items-start gap-8 md:grid-cols-[1fr_20rem]">
        <section aria-label="Accessible workspaces">
          {workspaces.isPending && (
            <p role="status" className="text-muted-foreground">
              Loading workspaces…
            </p>
          )}
          <Feedback error={workspaces.error} />
          {workspaces.isError && (
            <Button className="mt-3" onClick={() => void workspaces.refetch()}>
              Retry
            </Button>
          )}
          {workspaces.isSuccess &&
            (workspaces.data.length === 0 ? (
              <p className="text-muted-foreground">
                You don’t have any workspaces yet.
              </p>
            ) : (
              <ul className="divide-y border-y">
                {workspaces.data.map((workspace) => (
                  <li key={workspace.id} className="py-4">
                    <Link
                      className="font-medium underline-offset-4 hover:underline"
                      href={`/workspaces/${workspace.id}`}
                    >
                      {workspace.name}
                    </Link>
                    <p className="mt-1 text-sm text-muted-foreground capitalize">
                      {workspace.role}
                    </p>
                    {workspace.description && (
                      <p className="mt-2 break-words">
                        {workspace.description}
                      </p>
                    )}
                  </li>
                ))}
              </ul>
            ))}
        </section>
        <Card>
          <h2 className="text-lg font-semibold">Create a workspace</h2>
          <form className="mt-4 space-y-4" onSubmit={create}>
            <WorkspaceFields />
            <Feedback error={creation.error} />
            <Button className={primary} disabled={creation.isPending}>
              {creation.isPending ? "Creating…" : "Create workspace"}
            </Button>
          </form>
        </Card>
      </div>
    </>
  );
}
