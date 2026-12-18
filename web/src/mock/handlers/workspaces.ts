import { http, HttpResponse } from "msw";
import {
  WORKSPACES,
  WORKSPACE_MEMBERS,
  findWorkspace,
  removeWorkspace,
} from "../fixtures/workspaces";
import { AGENTS } from "../fixtures/agents";
import { nextId } from "../lib/seed";
import { httpError } from "../lib/errors";
import type { WorkspaceMemberRole } from "@/types/workspace";

export const workspaceHandlers = [
  http.get("/api/workspaces", () => {
    return HttpResponse.json(WORKSPACES);
  }),

  http.post("/api/workspaces", async ({ request }) => {
    const body = (await request.json()) as { slug: string; name: string };
    // Mirror the API: a new workspace starts with no catalog and no storage.
    const ws = {
      id: nextId("ws"),
      slug: body.slug,
      name: body.name,
      description: null,
      default_catalog: null,
      storage_backend_id: null,
      storage_backend_kind: null,
      created_at: new Date().toISOString(),
    };
    WORKSPACES.push(ws);
    return HttpResponse.json(ws, { status: 201 });
  }),

  http.get("/api/workspaces/:ws", ({ params }) => {
    const ws = findWorkspace(params.ws as string);
    if (!ws) return httpError(404, "Workspace not found");
    return HttpResponse.json(ws);
  }),

  http.patch("/api/workspaces/:ws", async ({ params, request }) => {
    const ws = findWorkspace(params.ws as string);
    if (!ws) return httpError(404, "Workspace not found");
    const body = (await request.json()) as {
      name?: string;
      description?: string;
      result_cache_enabled?: boolean;
      default_agent_id?: string | null;
      timezone?: string;
    };
    if (body.name != null) ws.name = body.name;
    if (body.timezone != null) ws.timezone = body.timezone;
    if (body.description != null) ws.description = body.description;
    if (body.result_cache_enabled != null)
      ws.result_cache_enabled = body.result_cache_enabled;
    // An explicit null clears it, as on the real API; an omitted field does not.
    if ("default_agent_id" in body) {
      const agent = AGENTS.find((a) => a.id === body.default_agent_id);
      if (body.default_agent_id != null && !agent)
        return httpError(404, "Agent not found");
      ws.default_agent_id = agent?.id ?? null;
      ws.default_agent = agent
        ? {
            id: agent.id,
            name: agent.name,
            provider: agent.provider ?? null,
            lifecycle: agent.lifecycle ?? null,
            status: agent.status,
            ready:
              agent.status !== "unavailable" && agent.capabilities !== null,
          }
        : null;
    }
    return HttpResponse.json(ws);
  }),

  // Agents in the mock come up at once, so the dialog that calls this can finish.
  http.post(
    "/api/workspaces/:ws/compute/start",
    async ({ params, request }) => {
      const ws = findWorkspace(params.ws as string);
      if (!ws) return httpError(404, "Workspace not found");
      const body = (await request.json()) as { agent_id?: string | null };
      const id = body.agent_id ?? ws.default_agent_id ?? AGENTS[0]?.id;
      const agent = AGENTS.find((a) => a.id === id);
      if (!agent) return httpError(404, "Agent not found");
      agent.lifecycle = "running";
      agent.status = "healthy";
      if (ws.default_agent?.id === agent.id)
        ws.default_agent = {
          ...ws.default_agent,
          lifecycle: "running",
          status: "healthy",
          ready: agent.capabilities !== null,
        };
      return HttpResponse.json(agent, { status: 202 });
    },
  ),

  http.delete("/api/workspaces/:ws", ({ params }) => {
    const ws = findWorkspace(params.ws as string);
    if (!ws) return httpError(404, "Workspace not found");
    removeWorkspace(ws.id);
    return new HttpResponse(null, { status: 204 });
  }),

  http.get("/api/workspaces/:ws/members", ({ params }) => {
    const ws = findWorkspace(params.ws as string);
    if (!ws) return httpError(404, "Workspace not found");
    return HttpResponse.json(WORKSPACE_MEMBERS[ws.id] ?? []);
  }),

  http.post("/api/workspaces/:ws/members", async ({ params, request }) => {
    const ws = findWorkspace(params.ws as string);
    if (!ws) return httpError(404, "Workspace not found");
    const body = (await request.json()) as {
      user_id: string;
      role?: WorkspaceMemberRole;
    };
    const member = {
      workspace_id: ws.id,
      user_id: body.user_id,
      role: body.role ?? "reader",
    };
    const members = WORKSPACE_MEMBERS[ws.id] ?? (WORKSPACE_MEMBERS[ws.id] = []);
    members.push(member);
    return HttpResponse.json(member, { status: 201 });
  }),
];
