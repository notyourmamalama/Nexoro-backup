/** What the signed-in person has seen of this workspace's notifications, kept by the server for all their devices. */

import { apiFetch } from "./client";
import type { Notice } from "./dashboard";

export type Kind = "ready" | "failed"; // a waiting approval cannot be switched off
export type Marks = { read_until: string; read: string[]; off: Kind[] };

const path = (t: string) => `/api/v1/client/tenants/${encodeURIComponent(t)}/notices`;

export const getMarks = (t: string) => apiFetch<Marks>(path(t));
export const markRead = (t: string, body: { until?: string; ids: string[] }) =>
  apiFetch<Marks>(`${path(t)}/read`, { method: "POST", body });
export const chooseKinds = (t: string, off: Kind[]) =>
  apiFetch<Marks>(`${path(t)}/choices`, { method: "PUT", body: { off } });

/** An approval is read one by one: it may be older than the record and still wait. */
export const isUnread = (n: Notice, marks: Marks): boolean =>
  !marks.read.includes(n.id) &&
  (n.kind === "approval" || Date.parse(n.at) > Date.parse(marks.read_until));

/** Everything in this list and nothing newer: the time is the newest entry's, not the time of the click. */
export const allRead = (list: Notice[]): { until?: string; ids: string[] } => ({
  until: list.find((n) => n.kind !== "approval")?.at, // each kind comes newest first
  ids: list.filter((n) => n.kind === "approval").map((n) => n.id),
});
