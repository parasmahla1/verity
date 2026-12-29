import { Suspense } from "react";

import { Card } from "@/components/ui/card";
import { requestJson } from "@/lib/server-api";
import { clerkConfigured } from "@/lib/clerk-config";
import Link from "next/link";

export const dynamic = "force-dynamic";

function StatusCard({ status }: { status: "checking" | "online" | "offline" }) {
  const label = {
    checking: "Checking backend…",
    online: "Backend online",
    offline: "Backend unavailable",
  }[status];

  return (
    <Card
      className="inline-flex min-w-48 items-center gap-2.5 px-4 py-2.5 text-sm"
      role="status"
    >
      <span
        aria-hidden="true"
        className={
          status === "online"
            ? "size-2 rounded-full bg-primary"
            : "size-2 rounded-full bg-muted-foreground"
        }
      />
      {label}
    </Card>
  );
}

async function BackendStatus() {
  let online = false;
  try {
    const result = await requestJson<{ status: unknown }>(
      "/api/v1/health/live",
      {
        signal: AbortSignal.timeout(1800),
      },
    );
    online = result.status === "ok";
  } catch {
    // The homepage is available while the API is starting or offline.
  }

  return <StatusCard status={online ? "online" : "offline"} />;
}

export default function Home() {
  return (
    <div className="mx-auto flex min-h-dvh max-w-6xl flex-col px-6 sm:px-12">
      <header className="flex items-center gap-3 border-b py-6 text-xl font-semibold tracking-tight">
        <span
          aria-hidden="true"
          className="grid size-8 place-items-center rounded-sm bg-primary font-serif text-lg text-primary-foreground"
        >
          V
        </span>
        Verity
        <nav
          aria-label="Account"
          className="ml-auto flex items-center gap-4 text-sm"
        >
          {clerkConfigured() && (
            <Link
              className="underline-offset-4 hover:underline"
              href="/dashboard"
            >
              Workspaces
            </Link>
          )}
        </nav>
      </header>
      <main className="flex flex-1 flex-col justify-center py-20 sm:py-28">
        <h1 className="max-w-3xl font-serif text-5xl leading-tight tracking-tight text-balance sm:text-7xl">
          Answers you can verify.
        </h1>
        <p className="mt-6 max-w-xl text-lg leading-relaxed text-muted-foreground sm:text-xl">
          Verity is a research platform in development for querying and
          comparing document collections. Its goal is to connect each answer to
          the evidence that supports it.
        </p>
        <div className="mt-10">
          <Suspense fallback={<StatusCard status="checking" />}>
            <BackendStatus />
          </Suspense>
        </div>
      </main>
    </div>
  );
}
