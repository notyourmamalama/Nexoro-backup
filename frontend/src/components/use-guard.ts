"use client";

import { useCallback } from "react";

import { SecondStepError, SignedOutError } from "../lib/api/client"; // relative: the unit tests resolve no aliases
import { clearSession, goToSignIn } from "../lib/auth/session";

/** Sends a signed-out visitor to /login; any other failure becomes a message for the caller to show. */
export function useGuard() {
  const signedOut = useCallback(() => {
    clearSession();
    // A full load, not a router push: Next keeps left pages in memory, and the next person here could see them.
    goToSignIn();
  }, []);
  const explain = useCallback(
    (error: unknown, fallback: string): string | null => {
      if (error instanceof SecondStepError) return null; // the session stays: the code completes it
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
