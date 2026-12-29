"use client";

import Link from "next/link";
import { useActionState, useEffect, useRef, useState } from "react";

import { Button, primary } from "@/components/workspaces/forms";
import { requestJsonAt } from "@/lib/api-client";

import { acceptInvitation } from "./actions";
import {
  invitationFromHash,
  invitationHandleKey,
  invitationSignInPath,
  isInvitationHandle,
} from "./invitation-flow";

async function prepareInvitation() {
  const hash = window.location.hash;
  if (hash) {
    window.history.replaceState(
      window.history.state,
      "",
      window.location.pathname,
    );
    sessionStorage.removeItem(invitationHandleKey);
    const { handle } = await requestJsonAt<{ handle: string }>(
      "/invitations/accept/stage",
      {
        method: "POST",
        body: invitationFromHash(hash),
      },
    );
    if (!isInvitationHandle(handle)) return null;
    sessionStorage.setItem(invitationHandleKey, handle);
  }
  const handle = sessionStorage.getItem(invitationHandleKey);
  if (!isInvitationHandle(handle)) return null;
  const session = await requestJsonAt<{ signedIn: boolean }>(
    "/api/verity/session",
  ).catch(() => null);
  return { handle, signedIn: session?.signedIn ?? false };
}

export function InviteForm() {
  const [session, setSession] = useState<
    Awaited<ReturnType<typeof prepareInvitation>> | undefined
  >();
  const [result, accept, pending] = useActionState(acceptInvitation, null);
  const preparation = useRef<ReturnType<typeof prepareInvitation> | null>(null);

  useEffect(() => {
    let active = true;
    preparation.current ??= prepareInvitation();
    void preparation.current.then(
      (session) => {
        if (active) setSession(session);
      },
      () => {
        if (active) setSession(null);
      },
    );
    return () => {
      active = false;
    };
  }, []);

  if (session === undefined) return <p role="status">Checking invitation…</p>;
  if (!session)
    return <p role="alert">Open a valid invitation link to continue.</p>;
  if (!session.signedIn || result?.signIn)
    return (
      <div className="space-y-4">
        <p>
          Sign in or create an account and verify the email address the
          invitation was sent to.
        </p>
        <Link
          href={invitationSignInPath}
          className="inline-flex rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground"
        >
          Sign in to continue
        </Link>
      </div>
    );
  return (
    <form action={accept} className="space-y-4">
      <input type="hidden" name="handle" value={session.handle} />
      <p>
        Accept this invitation to join the workspace with your verified Clerk
        account.
      </p>
      {result && (
        <p role="alert" className="text-red-900">
          {result.message}
        </p>
      )}
      <Button className={primary} disabled={pending}>
        {pending ? "Accepting…" : "Accept invitation"}
      </Button>
    </form>
  );
}
