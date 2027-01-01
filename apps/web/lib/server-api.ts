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
  return requestJson<T>(path, {
    ...options,
    headers: await authorizationHeaders(options?.headers),
    signal: AbortSignal.timeout(10000),
  });
}

async function authorizationHeaders(inputHeaders?: HeadersInit) {
  const token = clerkConfigured() ? await (await auth()).getToken() : null;

  if (!token) {
    throw new ApiHttpError(
      401,
      null,
      "unauthenticated",
      "Sign in to continue.",
    );
  }
  const headers = new Headers(inputHeaders);
  headers.set("Authorization", `Bearer ${token}`);
  return headers;
}

export async function authenticatedDownload(
  path: `/${string}`,
  method: "GET" | "HEAD",
  signal: AbortSignal,
  headers?: HeadersInit,
) {
  return fetch(`${getApiBaseUrl()}${path}`, {
    method,
    signal,
    headers: await authorizationHeaders(headers),
    cache: "no-store",
    redirect: "error",
  });
}

export async function authenticatedResearch(
  path: `/${string}`,
  body: string,
  signal: AbortSignal,
) {
  return fetch(`${getApiBaseUrl()}${path}`, {
    method: "POST",
    signal,
    headers: await authorizationHeaders({
      "Content-Type": "application/json",
      Accept: "text/event-stream",
    }),
    body,
    cache: "no-store",
    redirect: "error",
  });
}
