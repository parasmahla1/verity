import { WorkspaceOverview } from "@/components/workspaces/workspace";

export default async function WorkspacePage({
  params,
}: {
  params: Promise<{ workspaceId: string }>;
}) {
  return <WorkspaceOverview id={(await params).workspaceId} />;
}
