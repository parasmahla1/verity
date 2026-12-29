import { clerkMiddleware } from "@clerk/nextjs/server";
import {
  NextResponse,
  type NextFetchEvent,
  type NextRequest,
} from "next/server";

import { clerkConfigured } from "@/lib/clerk-config";

const clerk = clerkMiddleware();

export default function proxy(request: NextRequest, event: NextFetchEvent) {
  const path = request.nextUrl.pathname;
  if (
    path.startsWith("/invitations/") &&
    (path.endsWith("/stage") || request.method !== "POST")
  ) {
    return NextResponse.next({
      headers: {
        "Referrer-Policy": "no-referrer",
        "Cache-Control": "private, no-store",
      },
    });
  }
  return clerkConfigured() ? clerk(request, event) : NextResponse.next();
}

export const config = {
  matcher: [
    "/dashboard/:path*",
    "/workspaces/:path*",
    "/sign-in/:path*",
    "/sign-up/:path*",
    "/invitations/:path*",
    "/api/verity/:path*",
  ],
};
