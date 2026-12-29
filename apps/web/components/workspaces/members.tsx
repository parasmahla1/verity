"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import {
  Button,
  Feedback,
  field,
  primary,
} from "@/components/workspaces/forms";
import { WorkspaceResource } from "@/components/workspaces/workspace";
import {
  keys,
  workspaceApi,
  type Invitation,
  type Member,
  type MemberRole,
  type Workspace,
} from "@/lib/workspaces";

export function WorkspaceMembers({ id }: { id: string }) {
  return (
    <WorkspaceResource id={id}>
      {(workspace, user) => (
        <MemberManagement
          key={workspace.id}
          workspace={workspace}
          user={user}
        />
      )}
    </WorkspaceResource>
  );
}

function MemberManagement({
  workspace,
  user,
}: {
  workspace: Workspace;
  user: string;
}) {
  const cache = useQueryClient();
  const router = useRouter();
  const id = workspace.id;
  const path = `/workspaces/${id}` as const;
  const members = useQuery({
    queryKey: keys.members(user, id),
    queryFn: ({ signal }) =>
      workspaceApi<Member[]>(`${path}/members`, { signal }),
  });
  const change = useMutation({
    mutationFn: async ({
      member,
      role,
    }: {
      member: string;
      role?: MemberRole;
    }) =>
      role
        ? workspaceApi<Member>(`${path}/members/${member}`, {
            method: "PATCH",
            body: { role },
          })
        : workspaceApi<void>(`${path}/members/${member}`, { method: "DELETE" }),
    onSuccess: () =>
      cache.invalidateQueries({
        queryKey: keys.members(user, id),
        exact: true,
      }),
  });
  const leave = useMutation({
    mutationFn: () => workspaceApi<void>(`${path}/leave`, { method: "POST" }),
    onSuccess: () => {
      cache.removeQueries({ queryKey: keys.workspace(user, id) });
      void cache.invalidateQueries({ queryKey: keys.list(user), exact: true });
      router.replace("/dashboard");
    },
  });

  return (
    <div className="space-y-6">
      <h1 className="font-serif text-4xl tracking-tight sm:text-5xl">
        Workspace members
      </h1>
      {members.isPending && <p role="status">Loading members…</p>}
      <Feedback error={members.error} />
      {members.isError && (
        <Button onClick={() => void members.refetch()}>Retry</Button>
      )}
      <Feedback error={change.error} />
      <ul className="divide-y border-y">
        {members.data?.map((member) => {
          const name =
            [member.user.first_name, member.user.last_name]
              .filter(Boolean)
              .join(" ") ||
            member.user.email ||
            "Workspace member";
          return (
            <li
              key={member.id}
              className="flex flex-wrap items-center gap-3 py-3"
            >
              {member.user.image_url ? (
                // Clerk can return provider-hosted avatars. Keep invitation and workspace URLs out of requests.
                // eslint-disable-next-line @next/next/no-img-element
                <img
                  src={member.user.image_url}
                  alt=""
                  referrerPolicy="no-referrer"
                  className="size-10 rounded-full border object-cover"
                />
              ) : (
                <span
                  aria-hidden
                  className="grid size-10 place-items-center rounded-full border bg-card"
                >
                  {name[0]}
                </span>
              )}
              <div className="min-w-0 flex-1">
                <p className="break-words font-medium">{name}</p>
                {member.user.email && member.user.email !== name && (
                  <p className="break-words text-sm text-muted-foreground">
                    {member.user.email}
                  </p>
                )}
                <p className="text-xs text-muted-foreground">
                  Joined {new Date(member.joined_at).toLocaleDateString()}
                </p>
              </div>
              {workspace.role === "owner" && member.role !== "owner" ? (
                <>
                  <select
                    aria-label={`Role for ${name}`}
                    value={member.role}
                    disabled={change.isPending}
                    className="rounded-md border bg-card px-2 py-2 text-sm"
                    onChange={(event) =>
                      change.mutate({
                        member: member.id,
                        role: event.target.value as MemberRole,
                      })
                    }
                  >
                    <option value="editor">Editor</option>
                    <option value="viewer">Viewer</option>
                  </select>
                  <Button
                    disabled={change.isPending}
                    onClick={() => {
                      if (window.confirm(`Remove ${name} from this workspace?`))
                        change.mutate({ member: member.id });
                    }}
                  >
                    Remove
                  </Button>
                </>
              ) : (
                <span className="text-sm capitalize">{member.role}</span>
              )}
            </li>
          );
        })}
      </ul>
      {workspace.role === "owner" ? (
        <Invitations user={user} id={id} />
      ) : (
        <section className="space-y-3">
          <Feedback error={leave.error} />
          <Button
            disabled={leave.isPending}
            onClick={() => {
              if (window.confirm(`Leave ${workspace.name}?`)) leave.mutate();
            }}
          >
            {leave.isPending ? "Leaving…" : "Leave workspace"}
          </Button>
        </section>
      )}
    </div>
  );
}

function Invitations({ user, id }: { user: string; id: string }) {
  const cache = useQueryClient();
  const path = `/workspaces/${id}/invitations` as const;
  const [copyFeedback, setCopyFeedback] = useState("");
  const [newLink, setNewLink] = useState("");
  const list = useQuery({
    queryKey: keys.invitations(user, id),
    queryFn: ({ signal }) => workspaceApi<Invitation[]>(path, { signal }),
  });
  const create = useMutation({
    mutationFn: async (data: FormData) => {
      const invitation = await workspaceApi<Invitation & { link: string }>(
        path,
        {
          method: "POST",
          body: {
            email: String(data.get("email") ?? "").trim(),
            role: String(data.get("role")),
          },
        },
      );
      setNewLink(invitation.link);
    },
    onSuccess: () =>
      cache.invalidateQueries({
        queryKey: keys.invitations(user, id),
        exact: true,
      }),
  });
  const revoke = useMutation({
    mutationFn: (invitation: string) =>
      workspaceApi<void>(`${path}/${invitation}`, { method: "DELETE" }),
    onSuccess: () => {
      setNewLink("");
      setCopyFeedback("");
      return cache.invalidateQueries({
        queryKey: keys.invitations(user, id),
        exact: true,
      });
    },
  });

  function invite(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setCopyFeedback("");
    setNewLink("");
    create.mutate(new FormData(event.currentTarget));
  }

  async function copy() {
    try {
      await navigator.clipboard.writeText(newLink);
      setCopyFeedback("Invitation link copied.");
    } catch {
      setCopyFeedback("Select the invitation link to copy it.");
    }
  }

  const pending = list.data?.filter((item) => item.status === "pending");
  return (
    <section className="mt-10 space-y-4 border-t pt-6">
      <h2 className="text-xl font-semibold">Invitations</h2>
      <form
        className="grid items-end gap-3 sm:grid-cols-[minmax(0,1fr)_10rem_auto]"
        onSubmit={invite}
      >
        <label className="space-y-2 text-sm">
          <span>Email address</span>
          <input
            type="email"
            name="email"
            required
            maxLength={254}
            className={field}
          />
        </label>
        <label className="space-y-2 text-sm">
          <span>Role</span>
          <select name="role" defaultValue="viewer" className={field}>
            <option value="viewer">Viewer</option>
            <option value="editor">Editor</option>
          </select>
        </label>
        <Button className={primary} disabled={create.isPending}>
          {create.isPending ? "Creating…" : "Create invitation"}
        </Button>
      </form>
      <Feedback error={create.error} />
      {newLink && (
        <div className="space-y-2 rounded-md border bg-card p-4">
          <label className="space-y-2 text-sm">
            <span>Invitation link</span>
            <input readOnly className={field} value={newLink} />
          </label>
          <Button onClick={() => void copy()}>Copy link</Button>
          <p role="status" className="text-sm">
            {copyFeedback}
          </p>
        </div>
      )}
      {list.isPending && <p role="status">Loading invitations…</p>}
      <Feedback error={list.error} />
      {list.isError && (
        <Button onClick={() => void list.refetch()}>Retry</Button>
      )}
      <Feedback error={revoke.error} />
      {pending?.length === 0 && (
        <p className="text-sm text-muted-foreground">No pending invitations.</p>
      )}
      <ul className="divide-y">
        {pending?.map((invitation) => (
          <li
            className="flex flex-wrap items-center justify-between gap-3 py-3"
            key={invitation.id}
          >
            <div>
              <p className="break-all font-medium">{invitation.email}</p>
              <p className="text-sm text-muted-foreground">
                <span className="capitalize">{invitation.role}</span> · Expires{" "}
                {new Date(invitation.expires_at).toLocaleDateString()}
              </p>
            </div>
            <Button
              disabled={revoke.isPending}
              onClick={() => revoke.mutate(invitation.id)}
            >
              Revoke
            </Button>
          </li>
        ))}
      </ul>
    </section>
  );
}
