# Authentication and workspace authorization

## Identity

Next.js uses Clerk to render sign-in and sign-up, protect workspace layouts, and provide sign-out through the user menu. An allowlisted same-origin API route forwards Clerk session bearer tokens to FastAPI. Browser mutations require the configured application origin. The browser's in-memory query cache uses the Clerk identity and workspace ID in its keys and is cleared when the session switches or signs out.

FastAPI verifies RS256 signatures with PyJWT. The trusted HTTPS issuer determines the JWKS URL and the expected issuer claim. The verifier requires the standard session claims, including `sid` and `azp`, validates time claims, checks the allowed browser origins, and enforces an audience when configured. Pending sessions are rejected. JWKS keys are cached for five minutes with a bounded, rate-limited refresh on an unknown key. The verifier does not use discovery URLs in tokens. [Clerk token verification](https://clerk.com/docs/guides/sessions/manual-jwt-verification) · [Clerk session claims](https://clerk.com/docs/guides/sessions/session-tokens)

After authentication, a unique Clerk ID maps to an internal UUID in `users`. PostgreSQL resolves concurrent provisioning with an insert-on-conflict transaction. `GET /api/v1/me` refreshes the display profile from Clerk at most once per 15-minute cache interval per sequential caller. Profile data can be absent before the first refresh. There are no webhooks, so profile updates and account changes reach Verity on subsequent authenticated requests. The display email can be unverified and has no authority over invitation acceptance.

Ordinary workspace requests verify signed sessions locally. A previously issued token can remain valid until it expires after a session is revoked at Clerk. Profile refresh and invitation acceptance fetch current provider account status.

## Tenant boundary and roles

| Permission | Owner | Editor | Viewer |
| --- | --- | --- | --- |
| Read workspace and members | Yes | Yes | Yes |
| Update or delete workspace | Yes |  |  |
| Create, list, or revoke invitations | Yes |  |  |
| Change or remove non-owner members | Yes |  |  |
| Leave workspace |  | Yes | Yes |
| List, inspect, and download workspace documents | Yes | Yes | Yes |
| Upload, rename, and remove workspace documents | Yes | Yes |  |
| Reprocess workspace documents and regenerate chunks | Yes | Yes |  |

The API resolves membership before access and gets roles from the database. Missing or inaccessible resources return HTTP 404. Workspace members without an operation's permission receive HTTP 403. Queries for members and invitations include the authorized workspace ID. Client-side role checks control UI visibility.

Revision `0002_workspaces` adds `users`, `workspaces`, `workspace_members`, and `workspace_invitations`. It follows the existing pgvector migration. A partial unique index permits one owner membership per workspace. Workspace creation inserts that membership in the same transaction. Owner demotion, removal, and leave are rejected. Workspace row locks serialize edits, deletions, and acceptance with membership changes. Workspace deletion requires an empty document library. It then removes membership and invitation rows through foreign keys and preserves users. [Document permissions and storage behavior](documents.md)

The current isolation layer is application authorization backed by database constraints. PostgreSQL row-level security remains a possible defense-in-depth layer for future tenant-owned resources. Workspace ownership transfer and lifecycle cleanup for future documents and stored objects require separate designs.

## Private research

Workspace owners, editors and viewers can search authorized documents and manage their own conversations. Every conversation and trace lookup requires current membership and creator ownership. Membership loss removes access, including access to an existing private conversation. Workspace owners have the same creator restriction. [Research APIs and source handling](retrieval.md)

## Invitations

Owners create editor or viewer invitations for a normalized email address. The link is returned once for manual sharing. PostgreSQL stores a digest of the random token, plus status and expiry. Invitations default to seven days and only one active pending invitation may exist per workspace and email. The API reports elapsed pending invitations as expired, and retires an expired row when issuing a replacement.

The raw token starts in a URL fragment. The public invite landing strips it before checking session state or navigating to Clerk. Verity temporarily stores it in a path-scoped, HttpOnly cookie and uses an opaque per-tab handle across sign-in. The link can be reopened if the 15-minute browser handoff expires. Visiting or signing in from the invitation does not accept it.

On explicit acceptance FastAPI fetches the authenticated user's current provider record and requires an exact normalized match to a verified Clerk email address, including eligible secondary addresses. Under the workspace lock it checks expiry and pending status again, adds the membership if needed, and marks the invitation consumed in the same transaction. Existing members retain their current roles. Repeat uses return HTTP 409, and expired or revoked invitations return HTTP 410.

## API endpoints

All routes below are under `/api/v1` and require a Clerk bearer token.

| Method and path | Purpose |
| --- | --- |
| `GET /me` | Provision and return the internal user profile |
| `POST /workspaces`, `GET /workspaces` | Create an owned workspace or list accessible workspaces |
| `GET /workspaces/{workspace_id}` | Retrieve workspace and effective role |
| `PATCH /workspaces/{workspace_id}`, `DELETE /workspaces/{workspace_id}` | Update or delete a workspace |
| `GET /workspaces/{workspace_id}/members` | List workspace members |
| `PATCH /workspaces/{workspace_id}/members/{member_id}`, `DELETE /workspaces/{workspace_id}/members/{member_id}` | Change a non-owner role or remove a member |
| `POST /workspaces/{workspace_id}/leave` | Remove the caller's non-owner membership |
| `POST /workspaces/{workspace_id}/invitations`, `GET /workspaces/{workspace_id}/invitations` | Create or list invitations |
| `DELETE /workspaces/{workspace_id}/invitations/{invitation_id}` | Revoke an active invitation |
| `POST /invitations/accept` | Accept with the raw token and a verified Clerk account |

## Live Clerk verification

After configuring Clerk and running migrations, use two browser profiles with separate Clerk accounts.

1. Sign up using the first profile, create a workspace, and verify the owner settings and member controls.
2. Invite the second account with a manually shared link. Open it signed out, sign in from the invitation screen, then explicitly accept it.
3. Confirm that the second account sees the workspace and members. Verify that it cannot open owner settings or manage invitations.
4. From the owner account, change the member's role and revoke another outstanding invite. Check that the revoked link fails. Sign out from the member menu and verify that the dashboard requires sign-in again.
