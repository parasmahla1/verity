import { ResearchAssistant } from "@/components/research/assistant";

export default async function ResearchPage({
  params,
}: {
  params: Promise<{ workspaceId: string }>;
}) {
  return <ResearchAssistant workspaceId={(await params).workspaceId} />;
}
