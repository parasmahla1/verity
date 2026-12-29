"use server";

import { cookies } from "next/headers";
import { redirect } from "next/navigation";

import { ApiHttpError } from "@/lib/api-client";
import { authenticatedJson } from "@/lib/server-api";
import type { Workspace } from "@/lib/workspaces";

import { invitationCookieName, invitationCookieOptions } from "./cookie";
import { isInvitationHandle, isInvitationToken } from "./invitation-flow";

export async function acceptInvitation(
  _previous: { message: string; signIn?: boolean } | null,
  data: FormData,
): Promise<{
  message: string;
  signIn?: boolean;
}> {
  const handle = data.get("handle");
  if (!isInvitationHandle(handle))
    return { message: "Open the invitation link again to continue." };
  const jar = await cookies();
  const cookie = invitationCookieName(handle);
  const token = jar.get(cookie)?.value;
  if (!isInvitationToken(token))
    return { message: "Open the invitation link again to continue." };

  let workspace: Workspace;
  try {
    workspace = await authenticatedJson<Workspace>(
      "/api/v1/invitations/accept",
      {
        method: "POST",
        body: { token },
      },
    );
  } catch (error) {
    if (error instanceof ApiHttpError)
      return { message: error.message, signIn: error.status === 401 };
    return {
      message: "Verity could not accept your invitation. Try again shortly.",
    };
  }
  jar.set(cookie, "", invitationCookieOptions(0));
  redirect(`/workspaces/${workspace.id}`);
}
