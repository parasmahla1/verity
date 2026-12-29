import { randomUUID } from "node:crypto";

import { NextResponse, type NextRequest } from "next/server";

import { webOrigin } from "@/lib/clerk-config";
import { invitationCookieName, invitationCookieOptions } from "../cookie";
import { isInvitationToken } from "../invitation-flow";

export async function POST(request: NextRequest) {
  const headers = {
    "Cache-Control": "private, no-store",
    "Referrer-Policy": "no-referrer",
  };
  if (request.headers.get("origin") !== webOrigin()) {
    return new NextResponse(null, { status: 403, headers });
  }
  const token: unknown = await request.json().catch(() => null);
  if (!isInvitationToken(token)) {
    return new NextResponse(null, { status: 422, headers });
  }

  const handle = randomUUID().replaceAll("-", "");
  const response = NextResponse.json({ handle }, { headers });
  response.cookies.set(
    invitationCookieName(handle),
    token,
    invitationCookieOptions(900),
  );
  return response;
}
