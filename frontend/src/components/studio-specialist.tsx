"use client";

import { addSpecialist, newSpecialist } from "../lib/api/studio";
import { ActionForm, Field, must, TierSelect } from "./studio-ui";

/** Staff add a specialist to a client. It joins the client's team reporting to the client's Lead; the server finds
 * the Lead and audits the change. */
export function StudioSpecialist({ tenant, onDone }: { tenant: string; onDone?: () => void }) {
  return (
    <ActionForm
      buttons={[{ label: "Add specialist", kind: "primary" }]}
      onDone={onDone}
      prepare={({ text }) => {
        const request = must(
          newSpecialist(
            tenant,
            text("name"),
            text("description"),
            text("instructions"),
            text("tier"),
            text("role"),
          ),
        );
        return {
          tenant,
          run: async () =>
            `Added the specialist ${(await addSpecialist(request)).agent_id}. It reports to the client's Lead.`,
        };
      }}
    >
      <Field label="Name">
        <input name="name" required maxLength={100} className="st-input" />
      </Field>
      <Field label="Specialization (optional)">
        <input name="role" maxLength={100} className="st-input" />
      </Field>
      <TierSelect />
      <Field label="Description (optional)" wide>
        <input name="description" maxLength={1000} className="st-input" />
      </Field>
      <Field label="Instructions" wide>
        <textarea name="instructions" required maxLength={8000} rows={5} className="st-input" />
      </Field>
    </ActionForm>
  );
}
