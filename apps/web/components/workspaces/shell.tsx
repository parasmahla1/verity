"use client";

import { UserButton, useAuth } from "@clerk/nextjs";
import {
  QueryClient,
  QueryClientProvider,
  useQuery,
} from "@tanstack/react-query";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useEffect, useState, type ReactNode } from "react";

import {
  keys,
  workspaceApi,
  type Profile,
  type Workspace,
} from "@/lib/workspaces";

export function WorkspaceShell({ children }: { children: ReactNode }) {
  const { isLoaded, userId, sessionId } = useAuth();
  if (!isLoaded)
    return (
      <p role="status" className="p-6">
        Loading your session…
      </p>
    );
  if (!userId || !sessionId) {
    return (
      <main className="p-6">
        <Link href="/sign-in">Sign in to Verity</Link>
      </main>
    );
  }
  return (
    <SessionShell key={sessionId} user={userId}>
      {children}
    </SessionShell>
  );
}

function SessionShell({
  user,
  children,
}: {
  user: string;
  children: ReactNode;
}) {
  const [cache] = useState(
    () =>
      new QueryClient({
        defaultOptions: { queries: { retry: false, staleTime: 15000 } },
      }),
  );
  useEffect(() => () => cache.clear(), [cache]);
  return (
    <QueryClientProvider client={cache}>
      <WorkspaceNavigation user={user} />
      <main
        id="workspace-content"
        className="mx-auto max-w-6xl px-5 py-8 sm:px-10 sm:py-12"
      >
        {children}
      </main>
    </QueryClientProvider>
  );
}

function WorkspaceNavigation({ user }: { user: string }) {
  const params = useParams<{ workspaceId?: string }>();
  const router = useRouter();
  const list = useQuery({
    queryKey: keys.list(user),
    queryFn: ({ signal }) =>
      workspaceApi<Workspace[]>("/workspaces", { signal }),
  });
  useQuery({
    queryKey: keys.me(user),
    queryFn: ({ signal }) => workspaceApi<Profile>("/me", { signal }),
    staleTime: 15 * 60 * 1000,
  });
  const workspace = list.data?.find((item) => item.id === params.workspaceId);
  const path = workspace && `/workspaces/${workspace.id}`;
  return (
    <header className="border-b bg-card">
      <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-x-5 gap-y-3 px-5 py-4 sm:px-10">
        <Link href="/" className="text-lg font-semibold">
          Verity
        </Link>
        <nav
          aria-label="Application"
          className="flex flex-wrap items-center gap-4 text-sm"
        >
          <Link href="/dashboard" className="hover:underline">
            Dashboard
          </Link>
          <select
            className="max-w-48 rounded-md border bg-card px-2 py-1"
            aria-label="Switch workspace"
            value={workspace?.id ?? ""}
            onChange={(event) =>
              router.push(
                event.target.value
                  ? `/workspaces/${event.target.value}`
                  : "/dashboard",
              )
            }
          >
            <option value="">Workspaces</option>
            {list.data?.map((item) => (
              <option key={item.id} value={item.id}>
                {item.name}
              </option>
            ))}
          </select>
          {path && (
            <>
              <Link href={path} className="hover:underline">
                Overview
              </Link>
              <Link href={`${path}/documents`} className="hover:underline">
                Documents
              </Link>
              <Link href={`${path}/research`} className="hover:underline">
                Research
              </Link>
              <Link href={`${path}/members`} className="hover:underline">
                Members
              </Link>
              {workspace.role === "owner" && (
                <Link href={`${path}/settings`} className="hover:underline">
                  Settings
                </Link>
              )}
            </>
          )}
        </nav>
        <div className="ml-auto">
          <UserButton />
        </div>
      </div>
    </header>
  );
}
