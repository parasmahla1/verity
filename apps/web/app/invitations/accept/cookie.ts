import "server-only";

import { webOrigin } from "@/lib/clerk-config";
import { invitationPath } from "./invitation-flow";

export function invitationCookieOptions(maxAge: number) {
  return {
    httpOnly: true,
    secure: webOrigin().startsWith("https:"),
    sameSite: "lax" as const,
    path: invitationPath,
    maxAge,
  };
}

export function invitationCookieName(handle: string) {
  return `verity_invitation_${handle}`;
}
