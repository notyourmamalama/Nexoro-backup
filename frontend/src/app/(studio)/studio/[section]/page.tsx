import type { Metadata } from "next";
import { notFound } from "next/navigation";
import type { ReactNode } from "react";

import { StudioActivity, StudioAgents } from "@/components/studio-agents";
import { StudioEmergency } from "@/components/studio-emergency";
import { STUDIO_ITEMS } from "@/components/studio-nav";
import {
  StudioApprovals,
  StudioAudit,
  StudioHealth,
  StudioIntegrationsPage,
  StudioMissing,
  StudioPermissionsPage,
  StudioProviders,
  StudioSettings,
  StudioSkillsPage,
} from "@/components/studio-platform";
import { PageHeader } from "@/components/studio-ui";
import { StudioUsage } from "@/components/studio-usage";
import { StudioClient } from "@/components/studio-workspace";
import { StudioInvitations, StudioWorkspaces } from "@/components/studio-workspaces";

const SECTIONS: Record<string, ReactNode> = {
  workspaces: <StudioWorkspaces />,
  client: <StudioClient />,
  invitations: <StudioInvitations />,
  agents: <StudioAgents />,
  templates: <StudioMissing slug="templates" />,
  skills: <StudioSkillsPage />,
  activity: <StudioActivity />,
  integrations: <StudioIntegrationsPage />,
  providers: <StudioProviders />,
  routing: <StudioMissing slug="routing" />,
  usage: <StudioUsage />,
  files: <StudioMissing slug="files" />,
  permissions: <StudioPermissionsPage />,
  audit: <StudioAudit />,
  approvals: <StudioApprovals />,
  emergency: (
    <>
      <PageHeader title="Emergency controls">
        Stop work at once: everything, one client or one agent.
      </PageHeader>
      <StudioEmergency />
    </>
  ),
  settings: <StudioSettings />,
  health: <StudioHealth />,
};

// drawn only after the access check in the layout, on purpose
export const instant = false;

export const generateStaticParams = () => Object.keys(SECTIONS).map((section) => ({ section }));

export async function generateMetadata({
  params,
}: PageProps<"/studio/[section]">): Promise<Metadata> {
  const { section } = await params;
  const item = STUDIO_ITEMS.find((i) => i.slug === section);
  return { title: `${item?.label ?? "Not found"} · Master Studio` };
}

export default async function StudioSection({ params }: PageProps<"/studio/[section]">) {
  const { section } = await params;
  if (!Object.hasOwn(SECTIONS, section)) notFound();
  return SECTIONS[section];
}
