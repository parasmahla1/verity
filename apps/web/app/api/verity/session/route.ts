import { auth } from "@clerk/nextjs/server";
import { NextResponse } from "next/server";

import { clerkConfigured } from "@/lib/clerk-config";

export async function GET() {
  const signedIn = clerkConfigured() && Boolean((await auth()).userId);
  return NextResponse.json(
    { signedIn },
    { headers: { "Cache-Control": "private, no-store" } },
  );
}
