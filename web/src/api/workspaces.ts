import { get, post, patch, del } from "./client";
import type { Agent } from "@/types/agent";
import type { Workspace, WorkspaceMember } from "@/types/workspace";

export const workspacesApi = {
  list: () => get<Workspace[]>("/workspaces"),

  get: (ws: string) => get<Workspace>(`/workspaces/${ws}`),

  // A new workspace starts with no catalog; storage is chosen per catalog.
  create: (data: { slug: string; name: string }) =>
    post<Workspace>("/workspaces", data),

  members: (ws: string) => get<WorkspaceMember[]>(`/workspaces/${ws}/members`),

  // Slug is not renameable — it is the routable /$ws/... segment.
  update: (
    ws: string,
    data: {
      name?: string;
      description?: string;
      result_cache_enabled?: boolean;
      // null clears it, back to automatic choice.
      default_agent_id?: string | null;
    },
  ) => patch<Workspace>(`/workspaces/${ws}`, data),

  remove: (ws: string) => del(`/workspaces/${ws}`),

  // Starts compute for the workspace without running anything on it: the named
  // agent, or with null whatever a query naming none would start.
  startCompute: (ws: string, agentId: string | null) =>
    post<Agent>(`/workspaces/${ws}/compute/start`, { agent_id: agentId }),
};
