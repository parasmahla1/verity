import type { Metadata } from "next";
import { connection } from "next/server";
import Link from "next/link";

import { clerkConfigured } from "@/lib/clerk-config";

import { InviteForm } from "./invite-form";

export const metadata: Metadata = {
  title: "Workspace invitation · Verity",
  referrer: "no-referrer",
  robots: { index: false, follow: false },
};

export default async function InvitePage() {
  await connection();
  const hasIdentity = clerkConfigured();
  return (
    <main className="mx-auto max-w-lg space-y-6 px-5 py-12">
      <Link href="/" className="text-xl font-semibold">
        Verity
      </Link>
      <h1 className="font-serif text-4xl tracking-tight">
        Workspace invitation
      </h1>
      {hasIdentity ? (
        <InviteForm />
      ) : (
        <p>Sign-in is unavailable until Clerk is configured.</p>
      )}
    </main>
  );
}
