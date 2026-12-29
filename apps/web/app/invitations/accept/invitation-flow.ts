export const invitationPath = "/invitations/accept";
export const invitationSignInPath =
  "/sign-in?redirect_url=%2Finvitations%2Faccept";
export const invitationHandleKey = "verity.invitation";

export function isInvitationToken(token: unknown): token is string {
  return typeof token === "string" && /^[A-Za-z0-9_-]{43}$/.test(token);
}

export function isInvitationHandle(handle: unknown): handle is string {
  return typeof handle === "string" && /^[a-f0-9]{32}$/.test(handle);
}

export function invitationFromHash(hash: string) {
  return hash.startsWith("#") ? hash.slice(1) : "";
}
