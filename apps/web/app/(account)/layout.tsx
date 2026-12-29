import { ClerkProvider } from "@clerk/nextjs";
import Link from "next/link";
import { connection } from "next/server";
import type { ReactNode } from "react";

import { clerkConfigured } from "@/lib/clerk-config";

export default async function AccountLayout({
  children,
}: {
  children: ReactNode;
}) {
  await connection();
  return (
    <main className="mx-auto flex min-h-dvh max-w-lg flex-col gap-8 px-5 py-10">
      <Link className="text-xl font-semibold" href="/">
        Verity
      </Link>
      {clerkConfigured() ? (
        <ClerkProvider dynamic signInUrl="/sign-in" signUpUrl="/sign-up">
          {children}
        </ClerkProvider>
      ) : (
        <p className="text-muted-foreground">
          Sign-in is unavailable until Clerk is configured.
        </p>
      )}
    </main>
  );
}
