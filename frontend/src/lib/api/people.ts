/** The names of the people in a workspace, by user id. Someone without a name is missing. */

import { apiBlob, apiFetch } from "./client";

export type Names = Record<string, string>;

const people = (t: string) => `/api/v1/client/tenants/${encodeURIComponent(t)}/people`;

export const getNames = async (t: string): Promise<Names> =>
  (await apiFetch<{ names: Names }>(people(t))).names;
/** Only ever the signed-in person's own name. */
export const renameMe = async (t: string, name: string): Promise<void> => {
  await apiBlob(`${people(t)}/me`, { method: "PUT", body: { name } }); // 204: no JSON body
};
