import { useEffect, useRef, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Loader2 } from "lucide-react";
import { toast } from "sonner";
import { agentsApi } from "@/api/agents";
import { workspacesApi } from "@/api/workspaces";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { useAgents } from "@/queries/agents";
import { useWorkspace } from "@/queries/workspaces";
import { agentRestartable, agentTierAtLeast, type Agent } from "@/types/agent";
import {
  dismissComputeRequest,
  takeComputeOpener,
  useComputeRequest,
} from "./computeRequest";

type ChoiceState = "running" | "starting" | "stopped" | "unavailable";

interface Choice {
  // Null is automatic compute: whatever a query naming no agent would start.
  id: string | null;
  name: string;
  detail: string;
  state: ChoiceState;
}

interface Watched {
  lifecycle: string;
  status: string;
}

function stateOf(agent: Watched, restartable: boolean): ChoiceState {
  if (agent.lifecycle === "running" && agent.status !== "unavailable")
    return "running";
  if (agent.lifecycle === "provisioning") return "starting";
  if (agent.lifecycle === "terminated" || agent.lifecycle === "failed")
    return restartable ? "stopped" : "unavailable";
  return "unavailable";
}

// The server's sentence arrives without a full stop; the dialog adds its own.
function sentence(text: string): string {
  const trimmed = text.trim();
  return /[.!?]$/.test(trimmed) ? trimmed : `${trimmed}.`;
}

// An agent usually connects within seconds; give up watching after three minutes.
const POLL_MS = 2000;
const WAIT_POLLS = 90;

const STATE_LABEL: Record<ChoiceState, string> = {
  running: "Running",
  starting: "Starting",
  stopped: "Stopped",
  unavailable: "Unavailable",
};

/**
 * Offers to start compute when an action needed it and none was running: the
 * workspace's default compute when it has one, else automatic compute and every
 * agent the caller may use. Opened by `requestCompute`; mounted once, in the app
 * shell. Once the started agent is connected it closes and re-runs the reads
 * that failed, and asks the user to retry the action itself.
 */
export function StartComputeDialog({ ws }: { ws: string }) {
  const request = useComputeRequest();
  const qc = useQueryClient();
  const { data: workspace } = useWorkspace(ws);
  const { data: agents } = useAgents();
  // `choice` is the row clicked (null for automatic) while its agent starts.
  const [pending, setPending] = useState<{
    choice: string | null;
    name: string;
  } | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  // Bumped by every start and by closing, so a superseded wait stops quietly.
  const run = useRef(0);

  const defaultAgent = workspace?.default_agent ?? null;

  /** Polls until `agent` is connected, then closes and retries failed reads. */
  async function waitUntilRunning(agent: Agent, viaDefault: boolean) {
    const mine = ++run.current;
    for (let i = 0; i < WAIT_POLLS; i++) {
      await new Promise((resolve) => setTimeout(resolve, POLL_MS));
      if (run.current !== mine) return;
      // The default may be restricted and so missing from the caller's agent
      // list; the workspace carries its live state either way.
      // Ready means connected *and* reported: an agent is connected a moment
      // before it says what it is, and until then nothing is sent to it.
      let lifecycle: string | undefined;
      let ready: boolean;
      try {
        if (viaDefault) {
          const found = (
            await qc.fetchQuery({
              queryKey: ["workspace", ws],
              queryFn: () => workspacesApi.get(ws),
              staleTime: 0,
            })
          ).default_agent;
          lifecycle = found?.lifecycle;
          ready = found?.ready === true;
        } else {
          const found = (
            await qc.fetchQuery({
              queryKey: ["agents"],
              queryFn: agentsApi.list,
              staleTime: 0,
            })
          ).find((a) => a.id === agent.id);
          lifecycle = found?.lifecycle;
          ready =
            found !== undefined &&
            stateOf(found, false) === "running" &&
            found.capabilities !== null;
        }
      } catch {
        continue;
      }
      if (run.current !== mine) return;
      // Failed, or stopped again before it was ready (by hand, or idle).
      if (
        lifecycle === "failed" ||
        lifecycle === "terminating" ||
        lifecycle === "terminated"
      ) {
        setPending(null);
        setFailure(`${agent.name} could not start.`);
        return;
      }
      if (ready) {
        setPending(null);
        dismissComputeRequest();
        toast.success(`${agent.name} is running`, {
          description: "Try the action again.",
        });
        void qc.refetchQueries({
          type: "active",
          predicate: (query) => query.state.status === "error",
        });
        return;
      }
    }
    setPending(null);
    setFailure(`${agent.name} is still starting. Try again in a minute.`);
  }

  const start = useMutation({
    mutationFn: (agentId: string | null) =>
      workspacesApi.startCompute(ws, agentId),
    onSuccess: (agent: Agent, choice: string | null) => {
      setFailure(null);
      setPending({ choice, name: agent.name });
      // So its row reads Starting at once rather than at the next poll.
      void qc.invalidateQueries({ queryKey: ["agents"], exact: true });
      void waitUntilRunning(agent, agent.id === defaultAgent?.id);
    },
    onError: (err: Error) => setFailure(err.message),
  });

  const choices: Choice[] = defaultAgent
    ? [
        {
          id: defaultAgent.id,
          name: defaultAgent.name,
          detail: "This workspace's default compute",
          state: stateOf(defaultAgent, true),
        },
      ]
    : [
        {
          id: null,
          name: "Automatic compute",
          detail: "Starts an agent for this workspace and stops it when idle",
          state: "stopped",
        },
        ...(agents ?? [])
          .filter(
            // Automatic compute stands for the pool's agents, which come and go.
            (a) =>
              agentTierAtLeast(a, "use") &&
              !a.automatic &&
              a.lifecycle !== "terminating",
          )
          .map((a) => ({
            id: a.id,
            name: a.name,
            detail: a.runtime?.display_name ?? "Compute",
            state: stateOf(a, agentRestartable(a)),
          })),
      ];

  // Compute that is already starting (another request began it) is watched like
  // one started here, so its row reads Starting and the dialog closes when it is up.
  const alreadyStarting = request
    ? choices.find((c) => c.state === "starting")
    : undefined;
  useEffect(() => {
    if (!alreadyStarting || pending !== null || failure !== null) return;
    if (start.isPending) return;
    // The API returns an agent that is already starting as it is.
    start.mutate(alreadyStarting.id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [alreadyStarting?.id, pending, failure]);

  function close(open: boolean) {
    if (open) return;
    run.current++;
    setPending(null);
    setFailure(null);
    dismissComputeRequest();
  }

  return (
    <Dialog open={request !== null} onOpenChange={close}>
      <DialogContent
        // One shrinkable column, so a long name or detail truncates instead of
        // widening the dialog past a phone's edge.
        className="max-w-md grid-cols-[minmax(0,1fr)]"
        onCloseAutoFocus={(event) => {
          const el = takeComputeOpener();
          if (el?.isConnected) {
            event.preventDefault();
            el.focus();
          }
        }}
      >
        <DialogHeader>
          <DialogTitle>Start compute</DialogTitle>
          <DialogDescription>
            {request ? sentence(request.message) : null} Start compute below,
            then try again.
          </DialogDescription>
        </DialogHeader>
        <ul className="divide-y divide-[var(--border-subtle)] rounded-md border border-[var(--border-subtle)]">
          {choices.map((choice) => {
            const waiting =
              (pending !== null && pending.choice === choice.id) ||
              choice.state === "starting";
            const state: ChoiceState = waiting ? "starting" : choice.state;
            return (
              <li
                key={choice.id ?? "automatic"}
                className="flex items-center gap-3 px-3 py-2"
              >
                <div className="min-w-0 flex-1">
                  <p className="truncate text-sm text-text-primary">
                    {choice.name}
                  </p>
                  <p className="text-xs text-text-tertiary [overflow-wrap:anywhere]">
                    {choice.detail}
                    {choice.id !== null && ` · ${STATE_LABEL[state]}`}
                  </p>
                </div>
                {/* "Start" and "Starting…" share one width, so the rows do not shift. */}
                <div className="flex w-[5.5rem] shrink-0 justify-end">
                  {waiting ? (
                    <span className="flex items-center gap-1.5 text-xs text-text-secondary">
                      <Loader2 className="size-3.5 animate-spin" />
                      Starting…
                    </span>
                  ) : (
                    <Button
                      size="sm"
                      variant="outline"
                      aria-label={`Start ${choice.name}`}
                      disabled={
                        start.isPending ||
                        pending !== null ||
                        alreadyStarting !== undefined ||
                        choice.state === "unavailable" ||
                        choice.state === "running"
                      }
                      onClick={() => start.mutate(choice.id)}
                    >
                      Start
                    </Button>
                  )}
                </div>
              </li>
            );
          })}
        </ul>
        <p role="status" className="sr-only">
          {pending ? `Starting ${pending.name}…` : ""}
        </p>
        {failure && (
          <p role="alert" className="text-xs text-[var(--status-failed)]">
            {failure}
          </p>
        )}
      </DialogContent>
    </Dialog>
  );
}
