import { WorkspaceMembers } from "@/components/workspaces/members";

export default async function MembersPage({
  params,
}: {
  params: Promise<{ workspaceId: string }>;
}) {
  return <WorkspaceMembers id={(await params).workspaceId} />;
}
