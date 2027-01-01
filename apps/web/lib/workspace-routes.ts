const UUID = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}";
const workspace = `workspaces/${UUID}`;
const conversation = `${workspace}/conversations/${UUID}`;
const document = `${workspace}/documents/${UUID}`;

const routes = {
  GET: new RegExp(
    `^(me|workspaces|${workspace}(?:/members|/invitations|/documents|/conversations|/research/documents|/retrieval-runs/${UUID}(?:/verification(?:/evidence/E[1-9][0-9]{0,6})?)?)?|${conversation}(?:/messages(?:/${UUID}/citations/E[1-9][0-9]{0,6})?)?|${document}(?:/download|/content|/ingestion|/indexing|/embedding-sets|/chunking|/chunk-sets(?:/${UUID}/chunks)?)?)$`,
    "i",
  ),
  POST: new RegExp(
    `^(workspaces|${workspace}/(?:leave|invitations|conversations|search)|${conversation}/messages|${document}/(?:reprocess|chunking/reprocess|indexing/reprocess))$`,
    "i",
  ),
  HEAD: new RegExp(`^${document}/(?:download|content)$`, "i"),
  PATCH: new RegExp(
    `^(${workspace}(?:/members/${UUID})?|${document}|${conversation})$`,
    "i",
  ),
  DELETE: new RegExp(
    `^(${workspace}(?:/(?:members|invitations)/${UUID})?|${document}|${conversation})$`,
    "i",
  ),
};

type Method = keyof typeof routes;

export function isWorkspaceRoute(
  method: string,
  segments: string[],
): method is Method {
  return (
    Object.hasOwn(routes, method) &&
    segments.every((segment) => !segment.includes("/")) &&
    routes[method as Method].test(segments.join("/"))
  );
}

export function workspaceFields(data: FormData) {
  return {
    name: String(data.get("name") ?? "").trim(),
    description: String(data.get("description") ?? "").trim() || null,
  };
}
