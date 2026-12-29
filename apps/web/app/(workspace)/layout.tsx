import { ClerkProvider } from "@clerk/nextjs";
import { auth } from "@clerk/nextjs/server";
import { redirect } from "next/navigation";
import { connection } from "next/server";
import type { ReactNode } from "react";

import { WorkspaceShell } from "@/components/workspaces/shell";
import { clerkConfigured } from "@/lib/clerk-config";

export default async function WorkspaceLayout({
  children,
}: {
  children: ReactNode;
}) {
  await connection();
  if (!clerkConfigured()) redirect("/sign-in");
  const { userId } = await auth();
  if (!userId) redirect("/sign-in");

  return (
    <ClerkProvider dynamic signInUrl="/sign-in" signUpUrl="/sign-up">
      <WorkspaceShell>{children}</WorkspaceShell>
    </ClerkProvider>
  );
}
