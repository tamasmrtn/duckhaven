import { describe, expect, it } from "vitest";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { server } from "@tests/mock/server";
import { createWrapper } from "@tests/utils";
import { AGENTS } from "@/mock/fixtures/agents";
import { StartComputeDialog } from "@/features/compute/StartComputeDialog";
import { requestCompute } from "@/features/compute/computeRequest";
import type { Agent } from "@/types/agent";

const WS = "acme-analytics";

function agent(fields: Partial<Agent>): Agent {
  return { ...AGENTS[0], access_tier: "use", ...fields } as Agent;
}

function renderDialog() {
  const { wrapper: Wrapper } = createWrapper();
  render(
    <Wrapper>
      <StartComputeDialog ws={WS} />
    </Wrapper>,
  );
  act(() => requestCompute("No compute is running to preview this table."));
}

describe("StartComputeDialog", () => {
  it("offers automatic compute and the agents you can use", async () => {
    server.use(
      http.get("/api/agents", () =>
        HttpResponse.json([
          agent({ id: "a1", name: "team-small", lifecycle: "terminated", status: "unavailable" }),
          agent({ id: "a2", name: "team-busy", lifecycle: "running", status: "healthy" }),
          agent({ id: "a3", name: "team-leaving", lifecycle: "terminating", status: "unavailable" }),
          agent({ id: "a4", name: "elastic-1d64", lifecycle: "terminated", status: "unavailable", automatic: true }),
        ]),
      ),
    );
    renderDialog();

    const dialog = await screen.findByRole("dialog", { name: "Start compute" });
    expect(dialog).toHaveTextContent("No compute is running to preview this table.");
    expect(
      within(dialog).getByRole("button", { name: "Start Automatic compute" }),
    ).toBeEnabled();
    expect(
      await within(dialog).findByRole("button", { name: "Start team-small" }),
    ).toBeEnabled();
    // Already running: nothing to start.
    expect(within(dialog).getByRole("button", { name: "Start team-busy" })).toBeDisabled();
    // On its way down: not offered.
    expect(within(dialog).queryByText("team-leaving")).not.toBeInTheDocument();
    // A pool agent: Automatic compute stands for it.
    expect(within(dialog).queryByText("elastic-1d64")).not.toBeInTheDocument();
  });

  it("offers only the workspace's default compute when it has one", async () => {
    server.use(
      http.get("/api/workspaces/:ws", () =>
        HttpResponse.json({
          id: "w1",
          slug: WS,
          name: "Acme",
          description: null,
          default_catalog: null,
          storage_backend_id: null,
          storage_backend_kind: null,
          created_at: "2026-01-01T00:00:00Z",
          default_agent_id: "d1",
          default_agent: {
            id: "d1",
            name: "team-default",
            provider: "docker",
            lifecycle: "terminated",
            status: "unavailable",
          },
        }),
      ),
    );
    renderDialog();

    const dialog = await screen.findByRole("dialog", { name: "Start compute" });
    expect(
      await within(dialog).findByRole("button", { name: "Start team-default" }),
    ).toBeEnabled();
    expect(within(dialog).queryByText("Automatic compute")).not.toBeInTheDocument();
  });

  it("starts the chosen agent and closes once it is connected", async () => {
    let started: unknown = null;
    let up = false;
    server.use(
      http.get("/api/agents", () =>
        HttpResponse.json([
          up
            ? agent({ id: "a1", name: "team-small", lifecycle: "running", status: "healthy" })
            : agent({ id: "a1", name: "team-small", lifecycle: "terminated", status: "unavailable" }),
        ]),
      ),
      http.post("/api/workspaces/:ws/compute/start", async ({ request }) => {
        started = await request.json();
        up = true;
        return HttpResponse.json(
          agent({ id: "a1", name: "team-small", lifecycle: "provisioning", status: "unavailable" }),
          { status: 202 },
        );
      }),
    );
    const user = userEvent.setup();
    renderDialog();

    const dialog = await screen.findByRole("dialog", { name: "Start compute" });
    await user.click(await within(dialog).findByRole("button", { name: "Start team-small" }));

    expect(started).toEqual({ agent_id: "a1" });
    expect(await within(dialog).findByText("Starting…")).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument(), {
      timeout: 5000,
    });
  }, 15000);

  it("waits until a connected agent has reported before closing", async () => {
    // Connected but not yet reported: nothing can run on it, so the dialog stays.
    server.use(
      http.get("/api/agents", () =>
        HttpResponse.json([
          agent({ id: "a1", name: "team-small", lifecycle: "running", status: "healthy", capabilities: null }),
        ]),
      ),
      http.post("/api/workspaces/:ws/compute/start", () =>
        HttpResponse.json(
          agent({ id: "a1", name: "team-small", lifecycle: "provisioning", status: "unavailable" }),
          { status: 202 },
        ),
      ),
    );
    const user = userEvent.setup();
    renderDialog();

    const dialog = await screen.findByRole("dialog", { name: "Start compute" });
    await user.click(within(dialog).getByRole("button", { name: "Start Automatic compute" }));
    await new Promise((resolve) => setTimeout(resolve, 2500));

    expect(screen.getByRole("dialog", { name: "Start compute" })).toHaveTextContent("Starting…");
  }, 15000);

  it("says so when the agent stops before it is ready", async () => {
    server.use(
      http.get("/api/agents", () =>
        HttpResponse.json([
          agent({ id: "a1", name: "team-small", lifecycle: "terminated", status: "unavailable" }),
        ]),
      ),
      http.post("/api/workspaces/:ws/compute/start", () =>
        HttpResponse.json(
          agent({ id: "a1", name: "team-small", lifecycle: "provisioning", status: "unavailable" }),
          { status: 202 },
        ),
      ),
    );
    const user = userEvent.setup();
    renderDialog();

    const dialog = await screen.findByRole("dialog", { name: "Start compute" });
    await user.click(await within(dialog).findByRole("button", { name: "Start team-small" }));

    expect(await within(dialog).findByRole("alert", {}, { timeout: 5000 })).toHaveTextContent(
      "team-small could not start.",
    );
  }, 15000);

  it("says why a start was refused", async () => {
    server.use(
      http.post("/api/workspaces/:ws/compute/start", () =>
        HttpResponse.json(
          {
            error: "runtime_retired",
            message: "The runtime this agent runs is retired.",
            details: null,
          },
          { status: 409 },
        ),
      ),
    );
    const user = userEvent.setup();
    renderDialog();

    const dialog = await screen.findByRole("dialog", { name: "Start compute" });
    await user.click(within(dialog).getByRole("button", { name: "Start Automatic compute" }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "The runtime this agent runs is retired.",
    );
  });
});
