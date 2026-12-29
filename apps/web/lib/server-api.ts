import "server-only";

import { auth } from "@clerk/nextjs/server";

import {
  ApiHttpError,
  requestJsonAt,
  type JsonRequest,
} from "@/lib/api-client";
import { clerkConfigured } from "@/lib/clerk-config";
import { getApiBaseUrl } from "@/lib/env";

export function requestJson<T>(path: `/${string}`, options?: JsonRequest) {
  return requestJsonAt<T>(`${getApiBaseUrl()}${path}`, options);
}

export async function authenticatedJson<T>(
  path: `/${string}`,
  options?: JsonRequest,
) {
  const token = clerkConfigured() ? await (await auth()).getToken() : null;

  if (!token) {
    throw new ApiHttpError(
      401,
      null,
      "unauthenticated",
      "Sign in to continue.",
    );
  }
  const headers = new Headers(options?.headers);
  headers.set("Authorization", `Bearer ${token}`);
  return requestJson<T>(path, {
    ...options,
    headers,
    signal: AbortSignal.timeout(10000),
  });
}
