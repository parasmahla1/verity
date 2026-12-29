const UUID = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}";
const workspace = `workspaces/${UUID}`;

const routes = {
  GET: new RegExp(
    `^(me|workspaces|${workspace}(?:/members|/invitations)?)$`,
    "i",
  ),
  POST: new RegExp(`^(workspaces|${workspace}/(?:leave|invitations))$`, "i"),
  PATCH: new RegExp(`^${workspace}(?:/members/${UUID})?$`, "i"),
  DELETE: new RegExp(
    `^${workspace}(?:/(?:members|invitations)/${UUID})?$`,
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
