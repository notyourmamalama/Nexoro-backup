"use client";

import { useRouter } from "next/navigation";
import { useCallback } from "react";

import { SignedOutError } from "@/lib/api/client";
import { clearSession } from "@/lib/auth/session";

/** Sends a signed-out visitor to /login; any other failure becomes a message for the caller to show. */
export function useGuard() {
  const router = useRouter();
  const signedOut = useCallback(() => {
    clearSession();
    router.replace("/login");
  }, [router]);
  const explain = useCallback(
    (error: unknown, fallback: string): string | null => {
      if (error instanceof SignedOutError) {
        signedOut();
        return null;
      }
      return error instanceof Error && error.message ? error.message : fallback;
    },
    [signedOut],
  );
  return { signedOut, explain };
}
