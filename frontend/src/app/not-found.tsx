import type { Metadata } from "next";
import Link from "next/link";

import { NOTICE_ACTION, NOTICE_LINK, NoticePage } from "@/components/notice-page";

export const metadata: Metadata = { title: "Page not found · Nexoro" };

export default function NotFound() {
  return (
    <NoticePage
      title="This page does not exist"
      text="The address may be mistyped, or the page has moved."
    >
      <Link href="/app" className={NOTICE_ACTION}>
        Open your workspace
      </Link>
      <Link href="/" className={NOTICE_LINK}>
        Front page
      </Link>
    </NoticePage>
  );
}
