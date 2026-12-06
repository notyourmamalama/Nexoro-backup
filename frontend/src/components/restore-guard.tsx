"use client";

import { useEffect } from "react";

import { guardRestore } from "@/lib/auth/restore";

export function RestoreGuard() {
  useEffect(() => guardRestore(window), []);
  return null;
}
