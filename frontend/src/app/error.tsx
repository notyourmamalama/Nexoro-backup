"use client";

import Link from "next/link";

import { NOTICE_ACTION, NOTICE_LINK, NoticePage } from "@/components/notice-page";

/** A page that broke while it was drawn. */
export default function PageError({ retry }: { retry: () => void }) {
  return (
    <NoticePage
      title="Something went wrong"
      text="This page stopped working. Try again, or go back to your workspace."
    >
      <button type="button" onClick={() => retry()} className={NOTICE_ACTION}>
        Try again
      </button>
      <Link href="/app" className={NOTICE_LINK}>
        Open your workspace
      </Link>
    </NoticePage>
  );
}
