import {
  memo,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { Link } from "@tanstack/react-router";
import {
  AlertTriangle,
  Sparkles,
  Plus,
  Send,
  CircleStop,
  X,
  ChevronRight,
  ChevronDown,
  ArrowDown,
  Loader2,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ScrollArea } from "@/components/ui/scroll-area";
import {
  useAssistantStatus,
  useConversation,
  useConversations,
  useCreateConversation,
} from "@/queries/assistant";
import { useCatalogs } from "@/queries/catalogs";
import { useThrottledText } from "@/hooks/useThrottledText";
import { EmptyState } from "@/components/ui/empty-state";
import { cn } from "@/utils";
import type { DocSource } from "@/types/assistant";
import { useAssistant } from "./AssistantContext";
import { ChatChartCard } from "./ChatChart";
import { ChatProposalCard } from "./ChatProposal";
import { ConversationList } from "./ConversationList";
import { CopyButton } from "./CopyButton";
import { Markdown } from "./Markdown";
import { ThinkingStatus } from "./ThinkingStatus";
import { ToolCallCard } from "./ToolCallCard";
import { WriteApprovalDialog } from "./WriteApprovalDialog";
import { useAssistantChat } from "./useAssistantChat";

// Shared pill/chip styling for the starter prompts, "View full result" link, and
// "Ask a follow-up" button, so a tweak stays a single edit.
const chipClass =
  "rounded-full border border-[var(--border-subtle)] px-3 py-1 text-xs text-text-secondary hover:border-[var(--brand-slate-blue)] hover:text-text-primary";

// How far from the bottom (px) the thread can sit and still count as following
// the stream. Covers a table or code block landing in one render, which makes
// the content taller than the scroll position for a moment.
const FOLLOW_THRESHOLD_PX = 64;

// The composer grows with what is typed (a failed query's error and SQL arrive
// pre-filled over many lines) up to this height, then scrolls.
const COMPOSER_MAX_HEIGHT_PX = 160;

const GENERIC_STARTER_PROMPTS = [
  "What data do I have access to?",
  "Help me write a SQL query.",
];

/** 2-3 example prompts scoped to the workspace's actual catalogs, so the empty
 * state suggests something concrete instead of a blank composer. */
function starterPrompts(catalogSlugs: string[]): string[] {
  if (catalogSlugs.length === 0) return GENERIC_STARTER_PROMPTS;
  const [first, second] = catalogSlugs;
  const prompts = [`What tables are in ${first}?`];
  if (second) {
    prompts.push(`Compare the schemas in ${first} and ${second}.`);
  } else {
    prompts.push(`Describe a table in ${first}.`);
  }
  prompts.push(`Show me a sample of data from ${first}.`);
  return prompts;
}

export function AssistantPanel({ ws }: { ws: string }) {
  const { closePanel, editorRef, dashboardRef, seedPrompt } = useAssistant();
  const { data: status } = useAssistantStatus(ws);
  const enabled = status?.enabled === true;
  // Off means there is nothing to show at all. Unusable is different: the feature
  // is on and past conversations are still worth reading, so only sending is
  // blocked. Both are known from the cached status before anything is sent, so no
  // turn starts and no model is called either way.
  const turnedOff = status?.enabled === false;
  const availability = status?.availability;
  const unusable =
    enabled && availability !== undefined && availability !== "ok";
  const cannotSend = turnedOff || unusable;
  const {
    data: conversations = [],
    isLoading: conversationsLoading,
    isError: conversationsError,
  } = useConversations(ws, { enabled });
  const { data: catalogs = [] } = useCatalogs(ws);
  const createConversation = useCreateConversation(ws);
  const [picked, setPicked] = useState<string | null>(null);

  const effectiveId =
    picked && conversations.some((c) => c.id === picked)
      ? picked
      : (conversations[0]?.id ?? null);

  const {
    data: detail,
    isLoading: detailLoading,
    isError: detailError,
  } = useConversation(ws, effectiveId);
  // A conversation is only fetched when one is selected, so its loading flag only
  // counts when there's an id to load.
  const loadingThread =
    conversationsLoading || (!!effectiveId && detailLoading);
  const threadLoadError = conversationsError || detailError;

  const getEditorSql = useCallback(
    () => editorRef.current?.getSql() ?? null,
    [editorRef],
  );
  const getCatalog = useCallback(
    () => editorRef.current?.getCatalog() ?? null,
    [editorRef],
  );
  const captureSelection = useCallback(
    () => editorRef.current?.captureSelection() ?? null,
    [editorRef],
  );
  const onProposeEdit = useCallback(
    (sql: string, explanation: string, scoped: boolean) =>
      editorRef.current?.proposeEdit(sql, explanation, scoped),
    [editorRef],
  );
  const getDashboard = useCallback(
    () => dashboardRef.current?.() ?? null,
    [dashboardRef],
  );
  const chat = useAssistantChat(ws, effectiveId, {
    getEditorSql,
    getCatalog,
    captureSelection,
    onProposeEdit,
    getDashboard,
  });
  const throttledStreamingText = useThrottledText(chat.streamingText, 750);

  // The panel unmounts while closed (see AppShell), so a seed from
  // openPanel(seed) — e.g. "Fix with Assistant" on a failed query — is only
  // ever this component's *initial* draft, never re-applied over an
  // in-progress edit.
  const [draft, setDraft] = useState(() => seedPrompt ?? "");
  // Activity (tool-call trace) is collapsed by default — it can get long.
  const [activityOpen, setActivityOpen] = useState(false);
  // Keyed by conversation id so switching to another long conversation
  // re-shows the notice instead of staying dismissed forever.
  const [dismissedTruncationFor, setDismissedTruncationFor] = useState<
    string | null
  >(null);
  const bottomRef = useRef<HTMLDivElement>(null);
  const composerRef = useRef<HTMLTextAreaElement>(null);
  // Whether the thread is following the newest content. A reader who scrolls up
  // to look back at a long answer while it is still streaming has left it, and
  // must not be pulled back down on every token.
  const followingRef = useRef(true);
  // The same fact as a value, for the control that offers the way back down. Keyed
  // by conversation, so switching to another one starts at its latest, and set only
  // when it changes, so scrolling does not re-render the thread.
  const [awayFrom, setAwayFrom] = useState<string | null>(null);
  const awayFromLatest = awayFrom !== null && awayFrom === effectiveId;
  const onThreadScroll = (e: React.UIEvent<HTMLDivElement>) => {
    const el = e.currentTarget;
    followingRef.current =
      el.scrollHeight - el.scrollTop - el.clientHeight <= FOLLOW_THRESHOLD_PX;
    setAwayFrom(followingRef.current ? null : effectiveId);
  };
  const jumpToLatest = () => {
    followingRef.current = true;
    setAwayFrom(null);
    bottomRef.current?.scrollIntoView({ block: "end" });
  };
  useEffect(() => {
    followingRef.current = true;
  }, [effectiveId]);
  useEffect(() => {
    // Instant, not smooth: this runs on every streamed token, and a smooth
    // scroll restarted that often never settles — it trails the growing bottom
    // in stops and starts.
    if (followingRef.current) {
      bottomRef.current?.scrollIntoView({ block: "end" });
    }
  }, [
    detail?.transcript.length,
    chat.pendingUserMessage,
    chat.streamingText,
    chat.streamingItems.length,
    chat.liveTools.length,
  ]);
  useLayoutEffect(() => {
    const el = composerRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, COMPOSER_MAX_HEIGHT_PX)}px`;
  }, [draft]);
  useEffect(() => {
    // Focus (not send) so the user can review or redact before it goes to
    // the model — the seed text is a raw engine error, which can echo data.
    if (seedPrompt) composerRef.current?.focus();
    // Mount-only: this mirrors the draft initializer above, which only ever
    // looks at seedPrompt on this same initial render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  // A seed given while the panel is open, such as asking about a dashboard
  // widget, fills the composer only when nothing is being written there.
  const seenSeed = useRef(seedPrompt);
  useEffect(() => {
    if (!seedPrompt || seedPrompt === seenSeed.current) return;
    seenSeed.current = seedPrompt;
    setDraft((d) => (d.trim() ? d : seedPrompt));
    composerRef.current?.focus();
  }, [seedPrompt]);

  const submit = async (overrideText?: string) => {
    const prompt = (overrideText ?? draft).trim();
    if (!prompt || chat.streaming || cannotSend) return;
    let id = effectiveId;
    if (!id) {
      const conv = await createConversation.mutateAsync(undefined);
      setPicked(conv.id);
      id = conv.id;
    }
    // Sending is a request to see the answer arrive, wherever the thread was.
    followingRef.current = true;
    chat.send(prompt, id);
    setDraft("");
  };

  const startNew = async () => {
    const conv = await createConversation.mutateAsync(undefined);
    setPicked(conv.id);
  };

  return (
    <div className="flex h-full flex-col">
      {/* Header */}
      <div className="flex items-center gap-2 border-b border-[var(--border-subtle)] px-3 py-2">
        <Sparkles className="size-4 text-[var(--brand-yellow)]" />
        <span className="text-sm font-medium">Assistant</span>
        {detail && (
          <Badge
            variant="outline"
            className="font-normal text-text-tertiary"
            title="Tokens used in this conversation (input / output)"
          >
            {detail.total_input_tokens.toLocaleString()} in ·{" "}
            {detail.total_output_tokens.toLocaleString()} out
          </Badge>
        )}
        <div className="ml-auto flex items-center gap-1">
          {!turnedOff && conversations.length > 0 && (
            <ConversationList
              ws={ws}
              conversations={conversations}
              activeId={effectiveId}
              onSelect={(id) => setPicked(id)}
            />
          )}
          {!turnedOff && (
            <Button
              size="icon"
              variant="ghost"
              className="size-7"
              onClick={startNew}
              aria-label="New conversation"
            >
              <Plus className="size-4" />
            </Button>
          )}
          <Button
            size="icon"
            variant="ghost"
            className="size-7"
            onClick={closePanel}
            aria-label="Close assistant"
          >
            <X className="size-4" />
          </Button>
        </div>
      </div>

      {!turnedOff &&
        detail?.history_truncated &&
        dismissedTruncationFor !== effectiveId && (
          <div className="flex items-center justify-between gap-2 border-b border-[var(--border-subtle)] px-3 py-1.5">
            <p className="text-sm text-text-tertiary" role="status">
              This conversation is long, so earlier messages are no longer part
              of its context.
            </p>
            <Button
              size="icon"
              variant="ghost"
              className="size-6 shrink-0"
              onClick={() => setDismissedTruncationFor(effectiveId)}
              aria-label="Dismiss notice"
            >
              <X className="size-3.5" />
            </Button>
          </div>
        )}

      {/* Why sending is blocked. A banner, not a replacement for the thread:
          reading past conversations needs no service-account access at all. */}
      {unusable && (
        <div className="border-b border-[var(--border-subtle)] px-3 py-2">
          <p className="text-sm text-text-secondary" role="status">
            {availability === "account_unavailable"
              ? "The assistant's service account is missing or disabled, so it can't answer anything. An admin can re-enable it under Service accounts."
              : "The assistant isn't a member of this workspace, so every question would come back denied. An admin can add the Assistant account under this workspace's members, then grant it the catalogs it should see."}
          </p>
        </div>
      )}

      {/* Thread (or the turned-off notice) */}
      {turnedOff ? (
        <div className="flex flex-1 items-center justify-center p-6">
          <EmptyState
            icon={Sparkles}
            title="Assistant is turned off"
            description="An administrator hasn't enabled the AI assistant for this deployment. Enable it (set ASSISTANT_ENABLED), or ask a DuckHaven admin to turn it on."
          />
        </div>
      ) : (
        <div className="relative flex min-h-0 flex-1 flex-col">
          <ScrollArea
            className="flex-1"
            viewportProps={{ onScroll: onThreadScroll }}
          >
            {/* A log, so it can be found and read as a conversation. Not live:
                what is announced is the mirror below, throttled, not every token. */}
            <div
              role="log"
              aria-label="Conversation"
              aria-live="off"
              className="flex flex-col gap-3 p-3"
            >
              {threadLoadError ? (
                <p className="text-sm text-destructive" role="alert">
                  Couldn't load your conversations. Reopen the panel to try
                  again.
                </p>
              ) : (
                loadingThread && (
                  <div className="flex justify-center p-6 text-text-tertiary">
                    <Loader2
                      className="size-4 animate-spin"
                      aria-label="Loading"
                    />
                  </div>
                )
              )}
              {!threadLoadError &&
                !loadingThread &&
                (!detail || detail.transcript.length === 0) &&
                !chat.pendingUserMessage &&
                !chat.streaming &&
                !chat.error &&
                !chat.stopped && (
                  <EmptyState
                    icon={Sparkles}
                    title="Ask about your data"
                    description="Or ask me to write SQL in your worksheet."
                    action={
                      <div className="flex flex-col items-center gap-1.5">
                        {starterPrompts(catalogs.map((c) => c.slug)).map(
                          (prompt) => (
                            <button
                              key={prompt}
                              type="button"
                              disabled={cannotSend}
                              onClick={() => void submit(prompt)}
                              className={cn(
                                chipClass,
                                cannotSend && "opacity-50",
                              )}
                            >
                              {prompt}
                            </button>
                          ),
                        )}
                      </div>
                    }
                  />
                )}
              {detail?.transcript.map((item, i) =>
                item.role === "chart" ? (
                  item.chart && (
                    <ChatChartCard
                      key={item.chart.tool_call_id}
                      ws={ws}
                      chart={item.chart}
                    />
                  )
                ) : item.role === "proposal" ? (
                  item.proposal && (
                    <ChatProposalCard
                      key={item.proposal.tool_call_id}
                      ws={ws}
                      card={item.proposal}
                    />
                  )
                ) : (
                  <Bubble
                    key={`message-${i}`}
                    role={item.role}
                    text={item.text}
                    sql={item.sql}
                    sources={item.sources}
                    unsupported={item.unsupported_numbers}
                  />
                ),
              )}
              {chat.pendingUserMessage && (
                <Bubble role="user" text={chat.pendingUserMessage} />
              )}
              {chat.error && (
                <div className="max-w-[90%] self-start space-y-1.5">
                  <p className="text-sm text-destructive" role="alert">
                    {chat.error}
                  </p>
                  <Button
                    size="sm"
                    variant="outline"
                    className="h-7 text-xs"
                    onClick={chat.regenerate}
                  >
                    Retry
                  </Button>
                </div>
              )}
              {chat.stopped && (
                <div className="max-w-[90%] self-start space-y-1.5">
                  <p className="text-sm text-text-tertiary" role="status">
                    Stopped.
                  </p>
                  <Button
                    size="sm"
                    variant="outline"
                    className="h-7 text-xs"
                    onClick={chat.regenerate}
                  >
                    Retry
                  </Button>
                </div>
              )}
              {chat.streamingItems.some(
                (item) => item.kind !== "text" || item.text !== "",
              ) && (
                <>
                  {chat.streamingItems.map((item, i) =>
                    item.kind === "chart" ? (
                      <ChatChartCard
                        key={item.chart.tool_call_id}
                        ws={ws}
                        chart={item.chart}
                      />
                    ) : item.kind === "proposal" ? (
                      <ChatProposalCard
                        key={item.proposal.tool_call_id}
                        ws={ws}
                        card={item.proposal}
                      />
                    ) : (
                      item.text !== "" && (
                        <Bubble
                          key={`streaming-${i}`}
                          role="assistant"
                          text={item.text}
                          streaming
                        />
                      )
                    ),
                  )}
                  {/* Throttled so screen readers get periodic updates, not one per token. */}
                  <div aria-live="polite" className="sr-only">
                    {throttledStreamingText}
                  </div>
                </>
              )}
              {chat.streaming && (
                <ThinkingStatus
                  currentTool={
                    chat.liveTools[chat.liveTools.length - 1]?.tool ?? null
                  }
                />
              )}
              {detail && detail.tool_calls.length > 0 && (
                <div className="space-y-1">
                  <button
                    type="button"
                    onClick={() => setActivityOpen((o) => !o)}
                    aria-expanded={activityOpen}
                    className="flex items-center gap-1 text-xs font-medium text-text-secondary hover:text-text-primary"
                  >
                    {activityOpen ? (
                      <ChevronDown className="size-3.5" />
                    ) : (
                      <ChevronRight className="size-3.5" />
                    )}
                    Activity ({detail.tool_calls.length})
                  </button>
                  {activityOpen &&
                    detail.tool_calls.map((call) => (
                      <ToolCallCard key={call.id} ws={ws} call={call} />
                    ))}
                </div>
              )}
              {!chat.streaming &&
                !chat.pending &&
                !chat.error &&
                chat.canRegenerate &&
                detail &&
                detail.transcript.length > 0 &&
                detail.transcript[detail.transcript.length - 1].role !==
                  "user" && (
                  <Button
                    size="sm"
                    variant="ghost"
                    className="h-6 self-start text-xs text-text-tertiary"
                    onClick={chat.regenerate}
                  >
                    Regenerate
                  </Button>
                )}
              {!chat.streaming &&
                !chat.pending &&
                detail &&
                detail.transcript.length > 0 && (
                  <div className="flex flex-wrap gap-1.5">
                    {(() => {
                      const lastQuery = [...detail.tool_calls]
                        .reverse()
                        .find((c) => c.tool === "run_sql" && c.query_id);
                      return (
                        lastQuery && (
                          <Link
                            to="/$ws/queries/$queryId"
                            params={{ ws, queryId: lastQuery.query_id! }}
                            className={chipClass}
                          >
                            View full result
                          </Link>
                        )
                      );
                    })()}
                    {(() => {
                      const lastWithTables = [...detail.tool_calls]
                        .reverse()
                        .find((c) => c.tool === "run_sql" && c.tables?.length);
                      return lastWithTables?.tables?.map((t) => (
                        <Link
                          key={`${t.catalog}.${t.schema_name}.${t.table}`}
                          to="/$ws/catalog/$catalog/$schema/$table"
                          params={{
                            ws,
                            catalog: t.catalog,
                            schema: t.schema_name,
                            table: t.table,
                          }}
                          className={chipClass}
                        >
                          Open {t.table} in Catalog
                        </Link>
                      ));
                    })()}
                    <button
                      type="button"
                      onClick={() => composerRef.current?.focus()}
                      className={chipClass}
                    >
                      Ask a follow-up
                    </button>
                  </div>
                )}
              <div ref={bottomRef} />
            </div>
          </ScrollArea>
          {awayFromLatest && (
            <Button
              size="sm"
              variant="outline"
              onClick={jumpToLatest}
              className="absolute bottom-2 left-1/2 h-7 -translate-x-1/2 gap-1 rounded-full border-[var(--brand-slate-blue)] bg-[var(--bg-elevated)] text-xs shadow-lg"
            >
              <ArrowDown className="size-3.5" aria-hidden="true" />
              Jump to latest
            </Button>
          )}
        </div>
      )}

      {/* Composer */}
      <div className="border-t border-[var(--border-subtle)] p-2">
        <div className="flex items-end gap-2">
          <textarea
            ref={composerRef}
            aria-label="Message"
            value={draft}
            disabled={cannotSend}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              // Enter that confirms an IME composition (Chinese, Japanese, Korean)
              // is not a send. Safari reports the composition as already over
              // by the time the key arrives, but with the key code 229.
              if (
                e.key === "Enter" &&
                !e.shiftKey &&
                !e.nativeEvent.isComposing &&
                e.keyCode !== 229
              ) {
                e.preventDefault();
                void submit();
              }
            }}
            placeholder={
              turnedOff
                ? "Assistant is turned off"
                : unusable
                  ? "Assistant can't be used in this workspace"
                  : "Ask about your data…"
            }
            rows={1}
            className="max-h-40 flex-1 resize-none rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-2 text-sm outline-none focus-visible:ring-1 focus-visible:ring-[var(--brand-slate-blue)] disabled:opacity-50"
          />
          {chat.streaming ? (
            <Button
              size="icon"
              variant="outline"
              onClick={chat.stop}
              aria-label="Stop"
            >
              <CircleStop className="size-4" />
            </Button>
          ) : (
            <Button
              size="icon"
              onClick={() => void submit()}
              disabled={cannotSend || !draft.trim()}
              aria-label="Send"
            >
              <Send className="size-4" />
            </Button>
          )}
        </div>
      </div>

      <WriteApprovalDialog
        pending={chat.pending}
        onResolve={chat.resolveApproval}
      />
    </div>
  );
}

// Memoised: while a reply streams only its own bubble changes, and every other
// answer in the thread would otherwise be parsed as markdown again on each token.
const Bubble = memo(function Bubble({
  role,
  text,
  sql,
  sources,
  unsupported,
  streaming = false,
}: {
  role: "user" | "assistant";
  text: string;
  sql?: string | null;
  sources?: DocSource[] | null;
  // Numbers in the answer that no tool returned.
  unsupported?: string[] | null;
  streaming?: boolean;
}) {
  return (
    <div
      // Said who wrote it, so a screen reader moving through the thread is not left
      // to work that out from what the text says.
      role="article"
      aria-label={role === "user" ? "You said" : "The assistant said"}
      className={cn(
        "max-w-[90%] rounded-lg px-3 py-2 text-sm",
        role === "user"
          ? "self-end whitespace-pre-wrap bg-[var(--bg-brand)] text-[var(--text-on-brand)]"
          : "min-w-0 self-start border border-[var(--border-subtle)] bg-[var(--bg-surface)]",
      )}
    >
      {role === "assistant" ? (
        <Markdown streaming={streaming} links="named">
          {text}
        </Markdown>
      ) : (
        text
      )}
      {sql && (
        <div className="relative mt-2">
          <pre className="overflow-x-auto rounded bg-[var(--bg-code)] p-2 pr-8 font-mono text-xs text-[var(--text-code)]">
            {sql}
          </pre>
          <CopyButton
            text={sql}
            label="Copy SQL"
            className="absolute right-1 top-1 text-[var(--text-code)] hover:bg-white/10 hover:text-[var(--text-code)]"
          />
        </div>
      )}
      {sources && sources.length > 0 && (
        // The pages this answer was actually drawn from. The tool-call trace
        // records them too, but it is collapsed by default, and a citation the
        // reader has to expand a panel to find is not a citation.
        <div className="mt-2 flex flex-wrap items-center gap-1.5 border-t border-[var(--border-subtle)] pt-2">
          <span className="text-xs text-text-secondary">Sources</span>
          {sources.map((source) =>
            source.url ? (
              <a
                key={source.path}
                href={source.url}
                target="_blank"
                rel="noreferrer"
                className={chipClass}
                // Links to the docs for the version this deployment runs, not
                // to whatever the site publishes today.
                title={source.path}
              >
                {source.title}
              </a>
            ) : (
              <span key={source.path} className={chipClass} title={source.path}>
                {source.title}
              </span>
            ),
          )}
        </div>
      )}
      {unsupported && unsupported.length > 0 && (
        // Flagged, not removed: the number may be fine (worked out from
        // others, or quoted from the question), but nothing the assistant
        // read holds it as written.
        <p className="mt-2 flex items-start gap-1.5 border-t border-[var(--border-subtle)] pt-2 text-xs text-text-secondary">
          <AlertTriangle className="mt-0.5 size-3 shrink-0" aria-hidden />
          <span>
            Not in your question or any result the assistant read:{" "}
            {unsupported.join(", ")}. Check{" "}
            {unsupported.length === 1 ? "it" : "them"} before relying on{" "}
            {unsupported.length === 1 ? "it" : "them"}.
          </span>
        </p>
      )}
      {role === "assistant" && !streaming && (
        <div className="-mb-1 mt-2 flex justify-end">
          <CopyButton text={text} label="Copy answer" showLabel />
        </div>
      )}
    </div>
  );
});
