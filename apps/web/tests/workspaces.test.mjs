import { strict as assert } from "node:assert";
import { test } from "node:test";

import {
  invitationFromHash,
  invitationSignInPath,
  isInvitationToken,
} from "../app/invitations/accept/invitation-flow.ts";
import { isWorkspaceRoute, workspaceFields } from "../lib/workspace-routes.ts";

const id = "2939d846-2bd9-49f6-8cc9-b81ef839a7ff";

test("workspace forms send only supported fields and clear empty descriptions", () => {
  const form = new FormData();
  form.set("name", "  Research library ");
  form.set("description", "  ");
  form.set("created_by", "untrusted");
  assert.deepEqual(workspaceFields(form), {
    name: "Research library",
    description: null,
  });
  form.set("description", " Source material ");
  assert.equal(workspaceFields(form).description, "Source material");
});

test("the authenticated proxy permits workspace operations and blocks arbitrary paths", () => {
  assert.equal(isWorkspaceRoute("POST", ["workspaces"]), true);
  assert.equal(
    isWorkspaceRoute("PATCH", ["workspaces", id, "members", id]),
    true,
  );
  assert.equal(
    isWorkspaceRoute("DELETE", ["workspaces", id, "invitations", id]),
    true,
  );
  assert.equal(
    isWorkspaceRoute("PATCH", ["workspaces", id, "invitations", id]),
    false,
  );
  assert.equal(isWorkspaceRoute("GET", ["workspaces", "../me"]), false);
  assert.equal(isWorkspaceRoute("GET", ["workspaces", `${id}/members`]), false);
  assert.equal(isWorkspaceRoute("POST", ["invitations", "accept"]), false);
  assert.equal(isWorkspaceRoute("HEAD", ["me"]), false);
  const document = ["workspaces", id, "documents", id];
  assert.equal(isWorkspaceRoute("GET", [...document, "ingestion"]), true);
  assert.equal(isWorkspaceRoute("POST", [...document, "reprocess"]), true);
  assert.equal(isWorkspaceRoute("POST", [...document, "ingestion"]), false);
  assert.equal(isWorkspaceRoute("GET", [...document, "reprocess"]), false);
  assert.equal(isWorkspaceRoute("GET", [...document, "chunking"]), true);
  assert.equal(isWorkspaceRoute("GET", [...document, "indexing"]), true);
  assert.equal(isWorkspaceRoute("GET", [...document, "content"]), true);
  assert.equal(isWorkspaceRoute("HEAD", [...document, "content"]), true);
  assert.equal(isWorkspaceRoute("POST", [...document, "content"]), false);
  const conversation = ["workspaces", id, "conversations", id, "messages"];
  assert.equal(isWorkspaceRoute("POST", conversation), true);
  assert.equal(isWorkspaceRoute("GET", conversation), true);
  assert.equal(
    isWorkspaceRoute("GET", [...conversation, id, "citations", "E1"]),
    true,
  );
  assert.equal(
    isWorkspaceRoute("GET", [...conversation, id, "citations", "E0"]),
    false,
  );
  assert.equal(isWorkspaceRoute("POST", ["workspaces", id, "search"]), true);
  assert.equal(
    isWorkspaceRoute("GET", ["workspaces", id, "retrieval-runs", id]),
    true,
  );
  assert.equal(
    isWorkspaceRoute("POST", ["workspaces", id, "retrieval-runs", id]),
    false,
  );
  const assessment = ["workspaces", id, "retrieval-runs", id, "verification"];
  assert.equal(isWorkspaceRoute("GET", assessment), true);
  assert.equal(
    isWorkspaceRoute("GET", [...assessment, "evidence", "E2"]),
    true,
  );
  assert.equal(
    isWorkspaceRoute("GET", [...assessment, "evidence", "E0"]),
    false,
  );
  assert.equal(isWorkspaceRoute("POST", assessment), false);
  assert.equal(isWorkspaceRoute("GET", [...document, "embedding-sets"]), true);
  assert.equal(
    isWorkspaceRoute("POST", [...document, "indexing", "reprocess"]),
    true,
  );
  assert.equal(
    isWorkspaceRoute("POST", [...document, "embedding-sets"]),
    false,
  );
  assert.equal(
    isWorkspaceRoute("GET", [...document, "chunk-sets", id, "chunks"]),
    true,
  );
  assert.equal(
    isWorkspaceRoute("GET", [...document, "chunk-sets", "../", "chunks"]),
    false,
  );
  assert.equal(
    isWorkspaceRoute("POST", [...document, "chunking", "reprocess"]),
    true,
  );
});

test("invitation secrets stay in the fragment flow and out of sign-in URLs", () => {
  const token = "A".repeat(43);
  assert.equal(invitationFromHash(`#${token}`), token);
  assert.equal(isInvitationToken(token), true);
  assert.equal(isInvitationToken(invitationFromHash(`#token=${token}`)), false);
  assert.equal(isInvitationToken(invitationFromHash("")), false);
  const signIn = new URL(invitationSignInPath, "http://localhost:3000");
  assert.equal(signIn.searchParams.get("redirect_url"), "/invitations/accept");
  assert.equal(signIn.href.includes(token), false);
});
