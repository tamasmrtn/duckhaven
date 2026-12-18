/**
 * Make the live stack self-bootstrapping so the suite runs against a fresh
 * `make compose-up`: ensure a first admin exists (consuming DH_SETUP_TOKEN when
 * the stack still needs one), that the analytics workspace exists, that it
 * has a default catalog (workspaces now start empty — catalogs are decoupled),
 * and that one agent is up, so no timed spec waits for a container to start.
 * All via the real API — the UI setup flow itself is asserted in bootstrap.spec.ts.
 */
import { request, type APIRequestContext, type FullConfig } from "@playwright/test";

import { ADMIN_EMAIL, ADMIN_PASSWORD, BASE_URL, WS_SLUG } from "./helpers";

const SETUP_TOKEN = process.env.DH_SETUP_TOKEN ?? "";
const E2E_AGENT = "e2e-compute";
// Pulling the agent image on a cold host can take a while; a warm start is seconds.
const AGENT_READY_TIMEOUT_MS = 300_000;

interface AgentRow {
  id: string;
  name: string;
  status: string;
  lifecycle: string;
  capabilities: unknown;
}

async function ensureAgent(ctx: APIRequestContext): Promise<void> {
  const agents: AgentRow[] = await (await ctx.get("/api/admin/agents")).json();
  const ours = agents.find((a) => a.name === E2E_AGENT);
  if (!ours) {
    const created = await ctx.post("/api/admin/agents/elastic", {
      // Idle for a day before it is stopped, so it outlives any run of the suite.
      data: { cpu: 2, memory_gb: 4, idle_timeout_minutes: 1440, name: E2E_AGENT },
    });
    if (!created.ok()) {
      throw new Error(`agent create failed: ${created.status()} ${await created.text()}`);
    }
  } else if (ours.lifecycle === "terminated" || ours.lifecycle === "failed") {
    const restarted = await ctx.post(`/api/admin/agents/${ours.id}/restart`);
    if (!restarted.ok()) {
      throw new Error(`agent restart failed: ${restarted.status()} ${await restarted.text()}`);
    }
  }

  const deadline = Date.now() + AGENT_READY_TIMEOUT_MS;
  while (Date.now() < deadline) {
    const rows: AgentRow[] = await (await ctx.get("/api/admin/agents")).json();
    const row = rows.find((a) => a.name === E2E_AGENT);
    if (row?.status === "healthy" && row.capabilities) return;
    if (row?.lifecycle === "failed") throw new Error(`agent ${E2E_AGENT} failed to start`);
    await new Promise((resolve) => setTimeout(resolve, 2_000));
  }
  throw new Error(`agent ${E2E_AGENT} not healthy within ${AGENT_READY_TIMEOUT_MS / 1000}s`);
}

export default async function globalSetup(_config: FullConfig): Promise<void> {
  const ctx = await request.newContext({ baseURL: BASE_URL });
  try {
    const status = await (await ctx.get("/api/setup/status")).json();
    if (status.needs_admin) {
      if (!SETUP_TOKEN) {
        throw new Error(
          "Stack needs a first admin but DH_SETUP_TOKEN is not set. Provide it via:\n" +
            "  docker compose -f deploy/docker-compose.yml cp api:/var/duckhaven/setup_token ./setup_token\n" +
            '  export DH_SETUP_TOKEN="$(cat ./setup_token)"',
        );
      }
      const created = await ctx.post("/api/setup/admin", {
        headers: { "X-Setup-Token": SETUP_TOKEN },
        data: { email: ADMIN_EMAIL, password: ADMIN_PASSWORD, name: "E2E Admin" },
      });
      if (!created.ok()) {
        throw new Error(`setup/admin failed: ${created.status()} ${await created.text()}`);
      }
    }

    const login = await ctx.post("/api/auth/login", {
      data: { email: ADMIN_EMAIL, password: ADMIN_PASSWORD },
    });
    if (!login.ok()) {
      throw new Error(`login failed: ${login.status()} ${await login.text()}`);
    }

    const workspaces = await (await ctx.get("/api/workspaces")).json();
    if (!workspaces.some((w: { slug: string }) => w.slug === WS_SLUG)) {
      const created = await ctx.post("/api/workspaces", {
        data: { slug: WS_SLUG, name: "Analytics" },
      });
      if (!created.ok() && created.status() !== 409) {
        throw new Error(`workspace create failed: ${created.status()} ${await created.text()}`);
      }
    }

    // Workspaces start with no catalog now; ensure the analytics workspace has a
    // default one (on bundled object storage) so worksheet queries can run.
    const catalogs = await (await ctx.get(`/api/workspaces/${WS_SLUG}/catalogs`)).json();
    if (Array.isArray(catalogs) && catalogs.length === 0) {
      const created = await ctx.post(`/api/workspaces/${WS_SLUG}/catalogs`, {
        data: { name: "analytics" },
      });
      if (!created.ok() && created.status() !== 409) {
        throw new Error(`catalog create failed: ${created.status()} ${await created.text()}`);
      }
    }

    await ensureAgent(ctx);
  } finally {
    await ctx.dispose();
  }
}
