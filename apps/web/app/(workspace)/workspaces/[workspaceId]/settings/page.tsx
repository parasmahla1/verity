import { WorkspaceSettings } from "@/components/workspaces/workspace";

export default async function SettingsPage({
  params,
}: {
  params: Promise<{ workspaceId: string }>;
}) {
  return <WorkspaceSettings id={(await params).workspaceId} />;
}
