import { describe, it, expect } from "vitest";
import { resolveWorksheetAgent } from "@/features/worksheet/state/resolveAgent";
import type { Agent } from "@/types/agent";
import type { DefaultAgent } from "@/types/workspace";

function agent(id: string, over: Partial<Agent> = {}): Agent {
  return {
    id,
    name: id,
    status: "healthy",
    capabilities: {
      duckdb_version: "1.5.5",
      extensions: ["httpfs", "iceberg", "ducklake", "postgres_scanner"],
      memory_limit_gb: 12,
      cores: 6,
      cpu_model: null,
      cpu_cores_physical: null,
      tailscale_ip: null,
      host: `${id}-host`,
    },
    last_ping_at: null,
    created_at: "2026-01-01T00:00:00Z",
    provider: "docker",
    lifecycle: "running",
    ...over,
  };
}

const offline = (id: string) => agent(id, { status: "unavailable" });
const stoppedElastic = (id: string) =>
  agent(id, {
    status: "unavailable",
    provider: "null",
    lifecycle: "terminated",
    capabilities: null,
  });
const noDuckLake = (id: string) =>
  agent(id, {
    capabilities: { ...agent(id).capabilities!, extensions: ["httpfs"] },
  });

const base = { worksheetAgentId: null, lastUsedAgentId: null };

describe("resolveWorksheetAgent", () => {
  it("never picks an offline agent just because it is listed first", () => {
    // The reported bug: a warm cache made agents[0] the default, and agents[0]
    // was an offline agent, so Run failed with "Agent not connected".
    const result = resolveWorksheetAgent({
      ...base,
      agents: [offline("test-agent-1"), agent("ducklake-bench")],
    });
    expect(result).toMatchObject({
      agentId: "ducklake-bench",
      source: "healthy",
    });
  });

  it("keeps the worksheet's own agent while it is usable", () => {
    const result = resolveWorksheetAgent({
      ...base,
      worksheetAgentId: "b",
      lastUsedAgentId: "a",
      agents: [agent("a"), agent("b")],
    });
    expect(result).toMatchObject({ agentId: "b", source: "worksheet" });
  });

  it("skips a worksheet agent that went offline or cannot serve the catalogs", () => {
    expect(
      resolveWorksheetAgent({
        ...base,
        worksheetAgentId: "down",
        agents: [offline("down"), agent("up")],
      }),
    ).toMatchObject({ agentId: "up" });
    expect(
      resolveWorksheetAgent({
        ...base,
        worksheetAgentId: "plain",
        catalogKinds: ["ducklake"],
        agents: [noDuckLake("plain"), agent("lake")],
      }),
    ).toMatchObject({ agentId: "lake" });
  });

  it("prefers the last-used agent over the first healthy one", () => {
    const result = resolveWorksheetAgent({
      ...base,
      lastUsedAgentId: "b",
      agents: [agent("a"), agent("b")],
    });
    expect(result).toMatchObject({ agentId: "b", source: "last-used" });
  });

  it("prefers a healthy agent over a degraded one", () => {
    const result = resolveWorksheetAgent({
      ...base,
      agents: [agent("slow", { status: "degraded" }), agent("fine")],
    });
    expect(result).toMatchObject({ agentId: "fine" });
  });

  it("falls back to a degraded agent", () => {
    const result = resolveWorksheetAgent({
      ...base,
      agents: [offline("down"), agent("slow", { status: "degraded" })],
    });
    expect(result).toMatchObject({ agentId: "slow" });
  });

  it("starts a stopped elastic agent when nothing is running", () => {
    const result = resolveWorksheetAgent({
      ...base,
      agents: [offline("down"), stoppedElastic("warehouse")],
    });
    expect(result).toEqual({
      agentId: "warehouse",
      source: "elastic-restart",
      willStart: true,
    });
  });

  it("does not pick an elastic agent that is merely disconnected", () => {
    // The API only restarts a terminated or failed instance; a running one
    // that lost its socket would just 503.
    const result = resolveWorksheetAgent({
      ...base,
      agents: [
        agent("gone", {
          status: "unavailable",
          provider: "null",
          lifecycle: "running",
        }),
      ],
    });
    expect(result).toEqual({ agentId: null, reason: "none-compatible" });
  });

  it("says why nothing was picked", () => {
    expect(resolveWorksheetAgent({ ...base, agents: [] })).toEqual({
      agentId: null,
      reason: "no-agents",
    });
    expect(
      resolveWorksheetAgent({
        ...base,
        catalogKinds: ["ducklake"],
        agents: [noDuckLake("a"), offline("b")],
      }),
    ).toEqual({ agentId: null, reason: "none-compatible" });
  });

  it("checks the storage backends as well as the catalog kinds", () => {
    const result = resolveWorksheetAgent({
      ...base,
      backends: ["adls_gen2"],
      agents: [
        agent("s3-only"),
        agent("azure", {
          capabilities: {
            ...agent("azure").capabilities!,
            extensions: ["httpfs", "azure"],
          },
        }),
      ],
    });
    expect(result).toMatchObject({ agentId: "azure" });
  });
  describe("runtimes", () => {
    const onRuntime = (
      id: string,
      runtime: Partial<NonNullable<Agent["runtime"]>>,
    ) =>
      agent(id, {
        runtime: {
          id: "1.5",
          display_name: "DuckDB 1.5",
          status: "ga",
          state: "ok",
          default: false,
          ...runtime,
        },
      });

    it("prefers the default runtime, as the server does when it picks", () => {
      const result = resolveWorksheetAgent({
        ...base,
        agents: [
          onRuntime("other-ga", { id: "1.6" }),
          onRuntime("default", { default: true }),
        ],
      });
      expect(result).toMatchObject({ agentId: "default", source: "healthy" });
    });

    it("never falls back to a beta runtime", () => {
      const result = resolveWorksheetAgent({
        ...base,
        agents: [onRuntime("beta", { id: "2.1", status: "beta" })],
      });
      expect(result).toEqual({ agentId: null, reason: "none-compatible" });
    });

    it("keeps a worksheet that names a beta agent on it", () => {
      const result = resolveWorksheetAgent({
        ...base,
        worksheetAgentId: "beta",
        agents: [
          onRuntime("beta", { id: "2.1", status: "beta" }),
          onRuntime("default", { default: true }),
        ],
      });
      expect(result).toMatchObject({ agentId: "beta", source: "worksheet" });
    });

    it("does not carry a beta agent over from another worksheet", () => {
      const result = resolveWorksheetAgent({
        ...base,
        lastUsedAgentId: "beta",
        agents: [
          onRuntime("beta", { id: "2.1", status: "beta" }),
          onRuntime("default", { default: true }),
        ],
      });
      expect(result).toMatchObject({ agentId: "default", source: "healthy" });
    });

    it("ranks a deprecated runtime after a generally available one", () => {
      const result = resolveWorksheetAgent({
        ...base,
        agents: [
          onRuntime("old", { id: "1.4", status: "deprecated" }),
          onRuntime("current", { id: "1.6" }),
        ],
      });
      expect(result).toMatchObject({ agentId: "current" });
    });

    it("skips an agent on an unsupported runtime", () => {
      const result = resolveWorksheetAgent({
        ...base,
        agents: [
          onRuntime("custom", { id: "9.9", state: "unrecognized" }),
          onRuntime("default", { default: true }),
        ],
      });
      expect(result).toMatchObject({ agentId: "default" });
    });
  });

  describe("a workspace default compute", () => {
    const wsDefault = (over: Partial<DefaultAgent> = {}): DefaultAgent => ({
      id: "team",
      name: "team",
      provider: "docker",
      lifecycle: "running",
      status: "healthy",
      ...over,
    });

    it("beats the last-used and the healthy agents", () => {
      const result = resolveWorksheetAgent({
        ...base,
        lastUsedAgentId: "a",
        workspaceDefault: wsDefault(),
        agents: [agent("a"), agent("team")],
      });
      expect(result).toMatchObject({
        agentId: "team",
        source: "workspace-default",
        willStart: false,
      });
    });

    it("yields to the worksheet's own agent while that is usable", () => {
      const result = resolveWorksheetAgent({
        ...base,
        worksheetAgentId: "b",
        workspaceDefault: wsDefault(),
        agents: [agent("b"), agent("team")],
      });
      expect(result).toMatchObject({ agentId: "b", source: "worksheet" });
    });

    it("is chosen when the member's own agent list does not hold it", () => {
      // The default is usable by every member without a grant, and the list
      // holds only agents they have one on, so it can be missing from it.
      const result = resolveWorksheetAgent({
        ...base,
        workspaceDefault: wsDefault(),
        agents: [],
      });
      expect(result).toMatchObject({
        agentId: "team",
        source: "workspace-default",
      });
    });

    it("is kept even when it is down, as the server does not substitute", () => {
      const result = resolveWorksheetAgent({
        ...base,
        workspaceDefault: wsDefault({ status: "unavailable" }),
        agents: [agent("a")],
      });
      expect(result).toMatchObject({ agentId: "team" });
    });

    it("starts a stopped elastic default for the run", () => {
      const result = resolveWorksheetAgent({
        ...base,
        workspaceDefault: wsDefault({
          status: "unavailable",
          provider: "null",
          lifecycle: "terminated",
        }),
        agents: [],
      });
      expect(result).toMatchObject({ agentId: "team", willStart: true });
    });

    it("does not start a default that is already starting", () => {
      const result = resolveWorksheetAgent({
        ...base,
        workspaceDefault: wsDefault({
          status: "unavailable",
          provider: "null",
          lifecycle: "provisioning",
        }),
        agents: [],
      });
      expect(result).toMatchObject({ agentId: "team", willStart: false });
    });

    it("changes nothing for a workspace without one", () => {
      const result = resolveWorksheetAgent({
        ...base,
        workspaceDefault: null,
        agents: [agent("a")],
      });
      expect(result).toMatchObject({ agentId: "a", source: "healthy" });
      expect(
        resolveWorksheetAgent({ ...base, workspaceDefault: null, agents: [] }),
      ).toEqual({ agentId: null, reason: "no-agents" });
    });
  });
});
