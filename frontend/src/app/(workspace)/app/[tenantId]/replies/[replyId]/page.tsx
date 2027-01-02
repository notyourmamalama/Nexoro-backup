"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";

import { BackLink } from "@/components/back-link";
import { LoadError } from "@/components/load-error";
import { ReplyAudit } from "@/components/reply-audit";
import { useGuard } from "@/components/use-guard";
import { getMe } from "@/lib/api/nexoro";
import { approveReply, getReview, rejectReply, resolveReply, reviseReply } from "@/lib/api/replies";
import { decisionNote, noun, offered, STATE_TEXT, type ReplyReview } from "@/lib/api/reply-view";

/** One proposed email: the exact message, the email it answers, and an explicit decision. */
function Review() {
  const { tenantId, replyId } = useParams<{ tenantId: string; replyId: string }>();
  const { explain } = useGuard();
  const router = useRouter();
  const [review, setReview] = useState<ReplyReview | null>(null);
  const [role, setRole] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [reason, setReason] = useState("");
  const [editing, setEditing] = useState(false);
  const [subject, setSubject] = useState("");
  const [body, setBody] = useState("");
  const [note, setNote] = useState("");

  const load = useCallback(() => {
    Promise.all([getReview(tenantId, replyId), getMe()])
      .then(([found, me]) => {
        setRole(me.memberships.find((m) => m.tenant_id === tenantId)?.role ?? null);
        setReview(found);
      })
      .catch((e: unknown) => setError(explain(e, "Could not load this reply.")));
  }, [tenantId, replyId, explain]);
  useEffect(load, [load]);

  async function decide(approve: boolean) {
    if (!review || !review.proposal.payload_digest) return;
    setBusy(true);
    setError(null);
    try {
      if (approve) await approveReply(tenantId, replyId, review.proposal.payload_digest);
      else await rejectReply(tenantId, replyId, reason.trim() || null);
      load();
    } catch (e) {
      setError(explain(e, "That decision could not be saved."));
    } finally {
      setBusy(false);
    }
  }

  async function revise() {
    if (!review) return;
    setBusy(true);
    setError(null);
    try {
      const next = await reviseReply(tenantId, replyId, {
        subject: subject.trim() || undefined,
        body: body.trim() || undefined,
      });
      router.push(`/app/${tenantId}/replies/${next.id}`);
    } catch (e) {
      setError(explain(e, "That version could not be saved."));
    } finally {
      setBusy(false);
    }
  }

  async function resolve(delivered: boolean) {
    setBusy(true);
    setError(null);
    try {
      await resolveReply(tenantId, replyId, delivered, note.trim() || null);
      load();
    } catch (e) {
      setError(explain(e, "That could not be recorded."));
    } finally {
      setBusy(false);
    }
  }

  const message = review ? decisionNote(review) : null;
  const thing = review ? noun(review) : "email";
  const isEmail = thing === "email";
  const actions = review ? offered(review, role) : null;
  return (
    <main className="mx-auto flex w-full max-w-3xl flex-1 flex-col gap-6 px-4 py-10">
      <BackLink href={`/app/${tenantId}/replies`}>Replies</BackLink>
      {error && review === null ? (
        <LoadError page message={error} />
      ) : error ? (
        <p role="alert" className="text-red-700 dark:text-red-400">
          {error}
        </p>
      ) : null}
      {review === null ? (
        error ? null : (
          <p className="text-sm text-neutral-500">Loading…</p>
        )
      ) : (
        <>
          <h1 className="text-2xl font-semibold tracking-tight">{STATE_TEXT[review.state]}</h1>
          <section
            aria-label={`The ${thing} that will be sent`}
            className="rounded-lg border border-neutral-300 p-4 dark:border-neutral-700"
          >
            <dl className="grid grid-cols-[6rem_1fr] gap-x-3 gap-y-1 text-sm">
              <dt className="text-neutral-500">From</dt>
              <dd>{review.proposal.inbox_address}</dd>
              <dt className="text-neutral-500">To</dt>
              <dd>{review.proposal.recipient}</dd>
              {isEmail ? (
                <>
                  <dt className="text-neutral-500">Subject</dt>
                  <dd>{review.proposal.subject}</dd>
                </>
              ) : null}
            </dl>
            <pre className="mt-3 font-sans text-sm whitespace-pre-wrap">{review.proposal.body}</pre>
            <p className="mt-3 text-xs text-neutral-500">
              Version {review.version}
              {review.expires_at
                ? ` · approval lasts until ${new Date(review.expires_at).toLocaleString()}`
                : ""}
            </p>
          </section>
          <section
            aria-label={`The ${thing} it answers`}
            className="rounded-lg border border-neutral-200 p-4 text-sm dark:border-neutral-800"
          >
            <h2 className="mb-1 font-medium">The {thing} it answers</h2>
            <p className="text-neutral-600 dark:text-neutral-400">
              From {review.inbound.sender}
              {isEmail ? ` · ${review.inbound.subject}` : ""}
            </p>
            <pre className="mt-2 font-sans whitespace-pre-wrap">{review.inbound.text}</pre>
          </section>
          <ReplyAudit
            tenantId={tenantId}
            proposal={review.proposal}
            refreshKey={`${review.state}:${review.proposal.status}`}
          />
          {message ? (
            <p role="status" className="text-sm text-amber-700 dark:text-amber-400">
              {message}
            </p>
          ) : null}
          {review.superseded_by ? (
            <Link
              href={`/app/${tenantId}/replies/${review.superseded_by}`}
              className="text-sm underline"
            >
              Open the newer version
            </Link>
          ) : null}
          {review.previous_id ? (
            <Link
              href={`/app/${tenantId}/replies/${review.previous_id}`}
              className="text-sm underline"
            >
              See the version this replaced
            </Link>
          ) : null}
          {actions?.ownerOnly ? (
            <p className="text-sm text-neutral-500">{actions.ownerOnly}</p>
          ) : null}
          {actions?.decide ? (
            <section className="flex flex-col gap-3">
              <input
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                maxLength={500}
                placeholder="Reason for rejecting (optional)"
                aria-label="Reason for rejecting"
                className="rounded-md border border-neutral-300 bg-transparent px-3 py-2 text-sm dark:border-neutral-700"
              />
              <div className="flex gap-3">
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void decide(true)}
                  className="rounded-md bg-neutral-900 px-4 py-2 text-white disabled:opacity-50 dark:bg-neutral-100 dark:text-neutral-900"
                >
                  Approve and send this exact {thing}
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void decide(false)}
                  className="rounded-md border border-neutral-300 px-4 py-2 disabled:opacity-50 dark:border-neutral-700"
                >
                  Reject
                </button>
              </div>
            </section>
          ) : null}
          {actions?.revise ? (
            <section className="flex flex-col gap-3" aria-label={`Edit this ${thing}`}>
              {editing ? (
                <>
                  {isEmail ? (
                    <input
                      value={subject}
                      onChange={(e) => setSubject(e.target.value)}
                      maxLength={300}
                      placeholder={review.proposal.subject}
                      aria-label="New subject"
                      className="rounded-md border border-neutral-300 bg-transparent px-3 py-2 text-sm dark:border-neutral-700"
                    />
                  ) : null}
                  <textarea
                    value={body}
                    onChange={(e) => setBody(e.target.value)}
                    rows={6}
                    maxLength={20000}
                    placeholder={review.proposal.body}
                    aria-label="New message"
                    className="rounded-md border border-neutral-300 bg-transparent px-3 py-2 text-sm dark:border-neutral-700"
                  />
                  <p className="text-xs text-neutral-500">
                    Saving creates a new version. Any earlier approval stops working and you will
                    need to approve the new version.
                  </p>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void revise()}
                    className="self-start rounded-md border border-neutral-400 px-4 py-2 disabled:opacity-50"
                  >
                    Save as a new version
                  </button>
                </>
              ) : (
                <button
                  type="button"
                  onClick={() => setEditing(true)}
                  className="self-start rounded-md border border-neutral-400 px-4 py-2"
                >
                  {review.state === "EXPIRED" ? "Renew for review" : `Edit this ${thing}`}
                </button>
              )}
            </section>
          ) : null}
          {actions?.resolve ? (
            <section
              className="flex flex-col gap-3"
              aria-label={`Record what the ${isEmail ? "Sent folder" : "conversation"} shows`}
            >
              <input
                value={note}
                onChange={(e) => setNote(e.target.value)}
                maxLength={300}
                placeholder="What you found (optional)"
                aria-label="What you found"
                className="rounded-md border border-neutral-300 bg-transparent px-3 py-2 text-sm dark:border-neutral-700"
              />
              <div className="flex gap-3">
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void resolve(true)}
                  className="rounded-md border border-neutral-400 px-4 py-2 disabled:opacity-50"
                >
                  {isEmail ? "It is in the Sent folder" : "It is in the conversation"}
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void resolve(false)}
                  className="rounded-md border border-neutral-400 px-4 py-2 disabled:opacity-50"
                >
                  It is not there
                </button>
              </div>
            </section>
          ) : null}
        </>
      )}
    </main>
  );
}

export default function ReviewPage() {
  return (
    <Suspense fallback={<p className="p-8 text-neutral-500">Loading…</p>}>
      <Review />
    </Suspense>
  );
}
