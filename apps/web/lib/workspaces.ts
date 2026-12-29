import {
  ApiHttpError,
  requestJsonAt,
  type JsonRequest,
} from "@/lib/api-client";

export type Role = "owner" | "editor" | "viewer";
export type MemberRole = Exclude<Role, "owner">;

export type Workspace = {
  id: string;
  name: string;
  description: string | null;
  role: Role;
  created_at: string;
  updated_at: string;
};

export type Profile = {
  id: string;
  email: string | null;
  first_name: string | null;
  last_name: string | null;
  image_url: string | null;
};

export type Member = {
  id: string;
  role: Role;
  joined_at: string;
  user: Profile;
};

export type Invitation = {
  id: string;
  email: string;
  role: MemberRole;
  status: "pending" | "accepted" | "expired" | "revoked";
  expires_at: string;
};

export function workspaceApi<T>(path: `/${string}`, options?: JsonRequest) {
  return requestJsonAt<T>(`/api/verity${path}`, options);
}

export const keys = {
  me: (user: string) => [user, "profile"] as const,
  list: (user: string) => [user, "workspaces"] as const,
  workspace: (user: string, id: string) => [user, "workspaces", id] as const,
  members: (user: string, id: string) =>
    [user, "workspaces", id, "members"] as const,
  invitations: (user: string, id: string) =>
    [user, "workspaces", id, "invitations"] as const,
};

export function displayError(error: Error) {
  if (error instanceof ApiHttpError) {
    if (error.status === 401)
      return "Your session has ended. Sign in to continue.";
    if (error.status === 404) return "This resource is unavailable.";
    if (error.status === 422) return "Check the form fields and try again.";
    return error.message;
  }
  return "The request failed. Try again.";
}
