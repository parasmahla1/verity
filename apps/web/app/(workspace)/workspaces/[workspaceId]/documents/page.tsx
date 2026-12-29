import { DocumentLibrary } from "@/components/documents/library";
import { getUploadConfig } from "@/lib/env";

export default async function DocumentsPage({
  params,
}: {
  params: Promise<{ workspaceId: string }>;
}) {
  return (
    <DocumentLibrary
      workspaceId={(await params).workspaceId}
      upload={getUploadConfig()}
    />
  );
}
