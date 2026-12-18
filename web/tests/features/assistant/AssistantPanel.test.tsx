import {
  describe,
  it,
  expect,
  vi,
  afterEach,
  beforeAll,
  afterAll,
} from "vitest";
import {
  configure,
  fireEvent,
  getConfig,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { renderWithProviders } from "@tests/utils";
import { server } from "@tests/mock/server";
import {
  CONVERSATIONS,
  setAssistantEnabled,
  setAssistantAvailability,
} from "@/mock/fixtures/assistant";
import { contrast, theme } from "./colourTokens";

// A streaming reply is mirrored, throttled, into a visually hidden aria-live
// region for screen readers. Text queries should read what a sighted user sees,
// not that copy: left in, it makes `getByText` find two elements as soon as the
// region catches up, and which tests that hits depends on how slow the runner is.
const originalIgnore = getConfig().defaultIgnore;
beforeAll(() => {
  configure({ defaultIgnore: `${originalIgnore}, [aria-live]` });
});
afterAll(() => {
  configure({ defaultIgnore: originalIgnore });
});

// The panel is a right-side dock opened from the top bar; render a workspace page
// so the worksheet editor bridge is live for the propose-edit test.
const ROUTE = "/acme-analytics/worksheets";

async function openPanel(user: ReturnType<typeof userEvent.setup>) {
  const toggle = await screen.findByRole("button", {
    name: "Toggle AI assistant",
  });
  await user.click(toggle);
}

/**
 * An SSE response the test drives frame by frame. Keeping the stream open is
 * what lets a test assert on a mid-turn state: a body that closes on its own
 * settles the turn, and the live bubbles are cleared for the transcript.
 */
function drivenStream() {
  const encoder = new TextEncoder();
  const handle: {
    push: (frame: object) => void;
    finish: () => void;
  } = { push: undefined!, finish: undefined! };
  server.use(
    http.post(
      "/api/workspaces/:ws/assistant/conversations/:id/messages",
      () =>
        new HttpResponse(
          new ReadableStream({
            start(controller) {
              handle.push = (frame) =>
                controller.enqueue(
                  encoder.encode(`data: ${JSON.stringify(frame)}\n\n`),
                );
              handle.finish = () => controller.close();
            },
          }),
          { headers: { "Content-Type": "text/event-stream" } },
        ),
    ),
  );
  return handle;
}

describe("AssistantPanel", () => {
  it("opens from the top bar and shows the seeded conversation", async () => {
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);

    expect(
      await screen.findByRole("complementary", { name: "AI assistant" }),
    ).toBeInTheDocument();
    expect(
      await screen.findByText("There are 42 events in the events table."),
    ).toBeInTheDocument();
  });

  it("shows token usage and the SQL a turn ran inline under the answer", async () => {
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);
    await screen.findByText("There are 42 events in the events table.");

    // Token usage badge in the header (seeded conversation: 120 in / 60 out).
    expect(screen.getByText("120 in · 60 out")).toBeInTheDocument();
    // The SQL that produced the answer is shown inline, not just in Activity.
    expect(screen.getByText("SELECT count(*) FROM events")).toBeInTheDocument();
  });

  it("cites the documentation pages an answer was drawn from", async () => {
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);
    await screen.findByText(/Use DuckDB's AT clause/);

    // The tool-call trace records the same pages, but Activity is collapsed by
    // default — a citation the reader must expand a panel to find is not one.
    expect(screen.getByText("Sources")).toBeInTheDocument();
    const link = screen.getByRole("link", { name: "Snapshots & time travel" });
    expect(link).toHaveAttribute(
      "href",
      "https://tamasmrtn.github.io/duckhaven/data/snapshots-time-travel/",
    );
    expect(
      screen.getByRole("link", { name: "SQL support" }),
    ).toBeInTheDocument();
  });

  it("shows no Sources row on an answer that read no documentation", async () => {
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);
    const answer = await screen.findByText(
      "There are 42 events in the events table.",
    );

    // Most turns cite nothing; an empty Sources heading would be noise on all
    // of them.
    expect(
      within(
        answer.closest("div.max-w-\\[90\\%\\]") as HTMLElement,
      ).queryByText("Sources"),
    ).not.toBeInTheDocument();
  });

  it("shows a dismissible notice when the conversation history is truncated", async () => {
    const conv = CONVERSATIONS.find((c) => c.id === "conv-1")!;
    conv.history_truncated = true;
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);
    await screen.findByText("There are 42 events in the events table.");

    const notice = screen.getByText(
      "This conversation is long — earlier messages are no longer part of its context.",
    );
    expect(notice).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Dismiss notice" }));
    expect(notice).not.toBeInTheDocument();
  });

  it("does not show the truncation notice for a conversation under the cap", async () => {
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);
    await screen.findByText("There are 42 events in the events table.");

    expect(
      screen.queryByText(
        "This conversation is long — earlier messages are no longer part of its context.",
      ),
    ).not.toBeInTheDocument();
  });

  it("searches and switches conversations from the history list", async () => {
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);
    await screen.findByText("There are 42 events in the events table.");

    await user.click(
      screen.getByRole("button", { name: "Conversation history" }),
    );
    expect(screen.getByText("Exploring events")).toBeInTheDocument();
    expect(screen.getByText("Revenue check")).toBeInTheDocument();

    await user.type(screen.getByLabelText("Search conversations"), "revenue");
    expect(screen.queryByText("Exploring events")).not.toBeInTheDocument();
    const target = screen.getByText("Revenue check");
    await user.click(target);

    // Switching conversations closes the popover and loads the other thread.
    await waitFor(() =>
      expect(screen.queryByText("Revenue check")).not.toBeInTheDocument(),
    );
    expect(
      screen.queryByText("There are 42 events in the events table."),
    ).not.toBeInTheDocument();
  });

  it("renames a conversation via the history list", async () => {
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);
    await screen.findByText("There are 42 events in the events table.");

    await user.click(
      screen.getByRole("button", { name: "Conversation history" }),
    );
    await user.click(
      screen.getByRole("button", { name: "Actions for Exploring events" }),
    );
    await user.click(screen.getByRole("menuitem", { name: "Rename" }));

    const titleInput = screen.getByLabelText("Conversation title");
    await user.clear(titleInput);
    await user.type(titleInput, "Event volume investigation{Enter}");
    await waitFor(() =>
      expect(
        screen.queryByLabelText("Conversation title"),
      ).not.toBeInTheDocument(),
    );

    // Reopen the list to confirm the rename was persisted.
    await user.click(
      screen.getByRole("button", { name: "Conversation history" }),
    );
    expect(
      await screen.findByText("Event volume investigation"),
    ).toBeInTheDocument();
  });

  it("deletes a conversation and falls back to another", async () => {
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);
    await screen.findByText("There are 42 events in the events table.");

    await user.click(
      screen.getByRole("button", { name: "Conversation history" }),
    );
    await user.click(
      screen.getByRole("button", { name: "Actions for Exploring events" }),
    );
    await user.click(screen.getByRole("menuitem", { name: "Delete" }));

    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Delete" }));

    // The deleted conversation is gone; the panel falls back to the other one.
    await waitFor(() =>
      expect(
        screen.queryByText("There are 42 events in the events table."),
      ).not.toBeInTheDocument(),
    );
  });

  it("shows a follow-up chip linking to the last query's result", async () => {
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);
    await screen.findByText("There are 42 events in the events table.");

    const link = screen.getByRole("link", { name: "View full result" });
    expect(link).toHaveAttribute("href", "/acme-analytics/queries/q-1");
    // The follow-up chip focuses the composer instead of submitting anything.
    await user.click(screen.getByRole("button", { name: "Ask a follow-up" }));
    expect(screen.getByLabelText("Message")).toHaveFocus();
  });

  it("shows an 'open in Catalog' chip for a table the last query touched", async () => {
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);
    await screen.findByText("There are 42 events in the events table.");

    const link = screen.getByRole("link", { name: "Open events in Catalog" });
    expect(link).toHaveAttribute(
      "href",
      "/acme-analytics/catalog/acme_analytics/raw/events",
    );
  });

  it("shows no catalog chip when the last query touched no resolvable table", async () => {
    const conv = CONVERSATIONS.find((c) => c.id === "conv-1")!;
    conv.tool_calls[0].tables = null;
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);
    await screen.findByText("There are 42 events in the events table.");

    expect(
      screen.queryByRole("link", { name: /open .* in catalog/i }),
    ).not.toBeInTheDocument();
  });

  it("shows one chip per distinct table when a query touches several", async () => {
    const conv = CONVERSATIONS.find((c) => c.id === "conv-1")!;
    conv.tool_calls[0].tables = [
      { catalog: "acme_analytics", schema_name: "raw", table: "events" },
      { catalog: "acme_analytics", schema_name: "raw", table: "users" },
    ];
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);
    await screen.findByText("There are 42 events in the events table.");

    expect(
      screen.getByRole("link", { name: "Open events in Catalog" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "Open users in Catalog" }),
    ).toBeInTheDocument();
  });

  it("suggests catalog-scoped starter prompts on a fresh conversation", async () => {
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: "/acme-research/worksheets" });
    await openPanel(user);

    const starter = await screen.findByRole("button", {
      name: "What tables are in acme_research?",
    });
    await user.click(starter);

    // Clicking a starter prompt submits it immediately, like typing and sending;
    // the starter chips disappear once the turn is under way.
    expect(
      await screen.findByText("Here is what I found."),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", {
        name: "What tables are in acme_research?",
      }),
    ).not.toBeInTheDocument();
  });

  it("collapses the Activity trace by default and expands it on click", async () => {
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);
    await screen.findByText("There are 42 events in the events table.");

    // Collapsed: a count is shown but the tool rows are hidden.
    const toggle = screen.getByRole("button", { name: /Activity \(1\)/ });
    expect(screen.queryByText("run_sql")).not.toBeInTheDocument();

    await user.click(toggle);
    expect(screen.getByText("run_sql")).toBeInTheDocument();
  });

  it("shows which page a documentation call opened", async () => {
    // Without the path the row reads "read_doc_page" and nothing else, which is
    // what the guide describes the Activity list as showing.
    const conv = CONVERSATIONS.find((c) => c.id === "conv-1")!;
    conv.tool_calls[0] = {
      ...conv.tool_calls[0],
      tool: "read_doc_page",
      args: { path: "reference/sql-support.md" },
    };
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);
    await screen.findByText("There are 42 events in the events table.");

    await user.click(screen.getByRole("button", { name: /Activity \(1\)/ }));

    expect(screen.getByText("reference/sql-support.md")).toBeInTheDocument();
  });

  it("echoes the user's message immediately, before the reply streams in", async () => {
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);
    await screen.findByText("There are 42 events in the events table.");

    const probe = "unique probe message one two three";
    await user.type(screen.getByLabelText("Message"), probe);
    await user.click(screen.getByRole("button", { name: "Send" }));

    // The user's message is visible right away (optimistic echo) while the
    // assistant reply is still streaming and not yet shown.
    expect(screen.getByText(probe)).toBeInTheDocument();
    expect(screen.queryByText("Here is what I found.")).not.toBeInTheDocument();

    // The reply then arrives, and the user's message remains (now persisted).
    expect(
      await screen.findByText("Here is what I found."),
    ).toBeInTheDocument();
    expect(screen.getByText(probe)).toBeInTheDocument();
  });

  it("streams an answer for a new message", async () => {
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);
    await screen.findByText("There are 42 events in the events table.");

    await user.type(screen.getByLabelText("Message"), "how many rows total?");
    await user.click(screen.getByRole("button", { name: "Send" }));

    expect(
      await screen.findByText("Here is what I found."),
    ).toBeInTheDocument();
  });

  it("marks numbers in an answer that nothing the assistant read holds", async () => {
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);
    await screen.findByText("There are 42 events in the events table.");

    await user.type(screen.getByLabelText("Message"), "guess the growth");
    await user.click(screen.getByRole("button", { name: "Send" }));

    // Flagged under the answer, which is left as written.
    expect(
      await screen.findByText(
        /Not in your question or any result the assistant read: 12%\./,
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Revenue grew about 12% on last year."),
    ).toBeInTheDocument();
  });

  it("sends the worksheet's active catalog with every turn", async () => {
    let capturedBody: { catalog?: string | null } | null = null;
    server.use(
      http.post(
        "/api/workspaces/:ws/assistant/conversations/:id/messages",
        async ({ request }) => {
          capturedBody = (await request.json()) as { catalog?: string | null };
          return new HttpResponse(
            `data: ${JSON.stringify({ type: "token", text: "ok" })}\n\ndata: ${JSON.stringify(
              {
                type: "done",
                message_id: "msg-x",
                usage: { input: 1, output: 1 },
              },
            )}\n\n`,
            { headers: { "Content-Type": "text/event-stream" } },
          );
        },
      ),
    );

    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);
    await screen.findByText("There are 42 events in the events table.");

    await user.type(screen.getByLabelText("Message"), "how many rows?");
    await user.click(screen.getByRole("button", { name: "Send" }));

    await waitFor(() => expect(capturedBody).not.toBeNull());
    expect(capturedBody?.catalog).toBe("acme_analytics");
  });

  it("shows an inline Retry on error and resends the same prompt on click", async () => {
    let attempt = 0;
    server.use(
      http.post(
        "/api/workspaces/:ws/assistant/conversations/:id/messages",
        async ({ params, request }) => {
          attempt += 1;
          if (attempt === 1) {
            return new HttpResponse(
              `data: ${JSON.stringify({ type: "error", message: "The assistant hit an internal error." })}\n\n`,
              { headers: { "Content-Type": "text/event-stream" } },
            );
          }
          const conv = CONVERSATIONS.find((c) => c.id === params.id);
          const { prompt } = (await request.json()) as { prompt: string };
          conv?.transcript.push({ role: "user", text: prompt, sql: null });
          conv?.transcript.push({
            role: "assistant",
            text: "Recovered.",
            sql: null,
          });
          return new HttpResponse(
            `data: ${JSON.stringify({ type: "token", text: "Recovered." })}\n\ndata: ${JSON.stringify(
              {
                type: "done",
                message_id: "msg-retry",
                usage: { input: 1, output: 1 },
              },
            )}\n\n`,
            { headers: { "Content-Type": "text/event-stream" } },
          );
        },
      ),
    );

    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);
    await screen.findByText("There are 42 events in the events table.");

    await user.type(screen.getByLabelText("Message"), "will this fail?");
    await user.click(screen.getByRole("button", { name: "Send" }));

    expect(
      await screen.findByText("The assistant hit an internal error."),
    ).toBeInTheDocument();
    // The failed prompt stays visible, anchoring the error to what caused it.
    expect(screen.getByText("will this fail?")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("Recovered.")).toBeInTheDocument();
    expect(
      screen.queryByText("The assistant hit an internal error."),
    ).not.toBeInTheDocument();
    expect(attempt).toBe(2);
  });

  it("regenerates the last answer as a new turn", async () => {
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);
    await screen.findByText("There are 42 events in the events table.");

    await user.type(screen.getByLabelText("Message"), "how many rows total?");
    await user.click(screen.getByRole("button", { name: "Send" }));
    await screen.findAllByText("Here is what I found.");

    await user.click(screen.getByRole("button", { name: "Regenerate" }));

    // Regenerating resends the same prompt as a new turn; both replies remain.
    await waitFor(() =>
      expect(screen.getAllByText("Here is what I found.")).toHaveLength(2),
    );
    expect(screen.getAllByText("how many rows total?")).toHaveLength(2);
  });

  it("stops a streaming turn: discards the partial and offers Retry", async () => {
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);
    await screen.findByText("There are 42 events in the events table.");

    // "hang" makes the mock stream a token then stay open until aborted.
    await user.type(screen.getByLabelText("Message"), "hang please");
    await user.click(screen.getByRole("button", { name: "Send" }));

    // The partial reply streams in (shown both as a bubble and, throttled, in
    // an aria-live region for screen readers, so query for either match).
    expect(await screen.findAllByText("thinking…")).not.toHaveLength(0);
    const stop = await screen.findByRole("button", { name: "Stop" });
    expect(
      screen.queryByRole("button", { name: "Send" }),
    ).not.toBeInTheDocument();

    await user.click(stop);

    // The server discards the turn, so the partial is cleared and a Stopped
    // note + Retry appears; the composer (Send) returns and the message stays.
    await waitFor(() =>
      expect(screen.queryByText("thinking…")).not.toBeInTheDocument(),
    );
    expect(screen.getByText("Stopped.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
    expect(
      await screen.findByRole("button", { name: "Send" }),
    ).toBeInTheDocument();
    expect(screen.getByText("hang please")).toBeInTheDocument();
  });

  it("does not render half-parsed markdown while a reply streams", async () => {
    // A stream the test drives frame by frame, so the assertion lands on a
    // known partial state instead of racing the transport.
    const stream = drivenStream();

    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);
    await screen.findByText("There are 42 events in the events table.");

    await user.type(screen.getByLabelText("Message"), "biggest tables?");
    await user.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(stream.push).toBeDefined());

    // A bold marker that has not closed yet. Asserting on the *presence* of the
    // stabilized text is what makes this bite: an unfixed panel renders the
    // literal "The **thr", so there is no element reading "The thr" to find,
    // and findByText waits for the frame rather than racing it.
    stream.push({ type: "token", text: "The **thr" });
    expect(await screen.findByText("The thr")).toBeInTheDocument();

    // Once the answer completes, nothing the stabilizer held back is lost.
    stream.push({
      type: "token",
      text: "ee** biggest tables:\n\n| Table | Rows |\n|---|---:|\n| events | 42 |\n",
    });
    expect(await screen.findByRole("table")).toBeInTheDocument();
    expect(
      await screen.findByRole("columnheader", { name: "Table" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "events" })).toBeInTheDocument();
    expect(screen.getByText("three").tagName).toBe("STRONG");

    stream.push({
      type: "done",
      message_id: "msg-md",
      usage: { input: 1, output: 1 },
    });
    stream.finish();
  });

  it("streams a multi-step reply as the messages the transcript will show", async () => {
    const stream = drivenStream();

    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);
    await screen.findByText("There are 42 events in the events table.");

    await user.type(
      screen.getByLabelText("Message"),
      "find the customer table",
    );
    await user.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(stream.push).toBeDefined());

    // Two model responses. Each opens with a `start` token, exactly as the
    // runner marks them, and neither carries whitespace at the seam.
    stream.push({ type: "token", text: "Checked the catalog.", start: true });
    const firstBubble = await screen.findByText("Checked the catalog.");

    stream.push({ type: "token", text: "Listing is denied.", start: true });
    stream.push({ type: "token", text: " Trying SQL instead." });
    const secondBubble = await screen.findByText(
      "Listing is denied. Trying SQL instead.",
    );

    // Separate messages, not one run-on bubble: neither contains the other.
    expect(firstBubble.textContent).toBe("Checked the catalog.");
    expect(secondBubble.textContent).not.toContain("Checked the catalog.");

    stream.push({
      type: "done",
      message_id: "msg-seg",
      usage: { input: 1, output: 1 },
    });
    stream.finish();
  });

  it("keeps one bubble when the server sends no message markers", async () => {
    // An older server never marks a boundary; the reply must still render.
    const stream = drivenStream();

    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);
    await screen.findByText("There are 42 events in the events table.");

    await user.type(screen.getByLabelText("Message"), "hello");
    await user.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(stream.push).toBeDefined());

    stream.push({ type: "token", text: "One " });
    stream.push({ type: "token", text: "bubble." });
    expect(await screen.findByText("One bubble.")).toBeInTheDocument();

    stream.push({
      type: "done",
      message_id: "msg-one",
      usage: { input: 1, output: 1 },
    });
    stream.finish();
  });

  it("clears a stale error/pending bubble when switching conversations", async () => {
    server.use(
      http.post(
        "/api/workspaces/:ws/assistant/conversations/:id/messages",
        () =>
          new HttpResponse(
            `data: ${JSON.stringify({ type: "error", message: "The assistant hit an internal error." })}\n\n`,
            { headers: { "Content-Type": "text/event-stream" } },
          ),
      ),
    );

    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);
    await screen.findByText("There are 42 events in the events table.");

    // Error a turn in the first conversation.
    await user.type(screen.getByLabelText("Message"), "unique failing prompt");
    await user.click(screen.getByRole("button", { name: "Send" }));
    expect(
      await screen.findByText("The assistant hit an internal error."),
    ).toBeInTheDocument();
    expect(screen.getByText("unique failing prompt")).toBeInTheDocument();

    // Switch to another conversation.
    await user.click(
      screen.getByRole("button", { name: "Conversation history" }),
    );
    await user.click(screen.getByText("Revenue check"));

    // The other conversation shows none of the first's transient state.
    await waitFor(() =>
      expect(
        screen.queryByText("The assistant hit an internal error."),
      ).not.toBeInTheDocument(),
    );
    expect(screen.queryByText("unique failing prompt")).not.toBeInTheDocument();
  });

  it("shows an inline error when the conversation list fails to load", async () => {
    server.use(
      http.get("/api/workspaces/:ws/assistant/conversations", () =>
        HttpResponse.json({ detail: "boom" }, { status: 500 }),
      ),
    );

    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);

    expect(
      await screen.findByText(/Couldn't load your conversations/i),
    ).toBeInTheDocument();
  });

  it("shows starter prompts for an existing but empty conversation", async () => {
    server.use(
      http.get(
        "/api/workspaces/:ws/assistant/conversations/:id",
        ({ params }) => {
          const conv = CONVERSATIONS.find((c) => c.id === params.id);
          if (!conv) return new HttpResponse(null, { status: 404 });
          return HttpResponse.json({
            ...conv,
            transcript: [],
            tool_calls: [],
          });
        },
      ),
    );

    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);

    // A selected conversation with an empty transcript falls back to the empty
    // state's starter prompts instead of rendering a blank thread. Getting there
    // needs two sequential fetches (the conversation list, then its detail), so
    // give this one more room than the default 1s findByRole timeout.
    expect(
      await screen.findByRole(
        "button",
        { name: "What tables are in acme_analytics?" },
        { timeout: 3000 },
      ),
    ).toBeInTheDocument();
  });

  it("prompts for approval when the assistant proposes a write", async () => {
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);
    await screen.findByText("There are 42 events in the events table.");

    await user.type(screen.getByLabelText("Message"), "delete the events");
    await user.click(screen.getByRole("button", { name: "Send" }));

    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Approve write?")).toBeInTheDocument();
    expect(within(dialog).getByText("DELETE FROM events")).toBeInTheDocument();
  });

  it("shows a turned-off notice and disables input when the assistant is off", async () => {
    setAssistantEnabled(false);
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);

    expect(
      await screen.findByText("Assistant is turned off"),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/ask a DuckHaven admin to turn it on/i),
    ).toBeInTheDocument();
    // The composer is present but disabled.
    expect(screen.getByLabelText("Message")).toBeDisabled();
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
  });

  it("blocks sending but keeps history when the assistant has no access", async () => {
    setAssistantAvailability({ "acme-analytics": "no_workspace_access" });
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);

    expect(
      await screen.findByText(/isn't a member of this workspace/i),
    ).toBeInTheDocument();
    // Distinct from the turned-off state: the feature is on, the account isn't.
    expect(
      screen.queryByText("Assistant is turned off"),
    ).not.toBeInTheDocument();

    // Past conversations stay readable — reading them needs no service-account
    // access at all, so losing access must not hide the audit trail.
    expect(
      await screen.findByText("There are 42 events in the events table."),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Conversation history" }),
    ).toBeInTheDocument();

    // But no turn can be started, so no model is called for a question that
    // could only come back denied.
    expect(screen.getByLabelText("Message")).toBeDisabled();
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
  });

  it("names re-enabling the account when that is the actual fix", async () => {
    setAssistantAvailability({ "acme-analytics": "account_unavailable" });
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);

    // Telling an admin to add a membership would send them somewhere that
    // cannot help, so this state says something different.
    expect(await screen.findByText(/missing or disabled/i)).toBeInTheDocument();
    expect(
      screen.queryByText(/isn't a member of this workspace/i),
    ).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
  });

  it("keeps the assistant usable in a workspace that does have access", async () => {
    // Access is per workspace; a block elsewhere must not leak into this one.
    setAssistantAvailability({ "other-workspace": "no_workspace_access" });
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);
    await screen.findByText("There are 42 events in the events table.");

    expect(screen.getByLabelText("Message")).not.toBeDisabled();
    expect(
      screen.queryByText(/isn't a member of this workspace/i),
    ).not.toBeInTheDocument();
  });

  it("proposes an editor edit that the user can accept", async () => {
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);
    await screen.findByText("There are 42 events in the events table.");

    await user.type(screen.getByLabelText("Message"), "write me a query");
    await user.click(screen.getByRole("button", { name: "Send" }));

    // The worksheet shows the AI-proposal bar with accept/reject.
    expect(
      await screen.findByText(/Assistant proposed changes/),
    ).toBeInTheDocument();
    const accept = screen.getByRole("button", { name: /Accept/ });
    await user.click(accept);
    await waitFor(() =>
      expect(
        screen.queryByText(/Assistant proposed changes/),
      ).not.toBeInTheDocument(),
    );
  });

  it("accepts a proposal spanning multiple changed blocks as a single unit", async () => {
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);
    await screen.findByText("There are 42 events in the events table.");

    await user.type(screen.getByLabelText("Message"), "multi-hunk edit please");
    await user.click(screen.getByRole("button", { name: "Send" }));

    // Multiple changed blocks still resolve through the same single
    // Accept/Reject bar — there's no per-hunk control.
    expect(
      await screen.findByText(/Assistant proposed changes/),
    ).toBeInTheDocument();
    const accept = screen.getByRole("button", { name: /Accept/ });
    await user.click(accept);
    await waitFor(() =>
      expect(
        screen.queryByText(/Assistant proposed changes/),
      ).not.toBeInTheDocument(),
    );
  });

  it("says who wrote each message, and calls the thread a conversation", async () => {
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);
    await screen.findByText("There are 42 events in the events table.");

    expect(
      screen.getByRole("log", { name: "Conversation" }),
    ).toBeInTheDocument();
    expect(
      screen.getAllByRole("article", { name: "You said" }).length,
    ).toBeGreaterThan(0);
    expect(
      screen.getAllByRole("article", { name: "The assistant said" }).length,
    ).toBeGreaterThan(0);
  });

  it("is not itself a live region: what a screen reader hears is the throttled mirror", async () => {
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await openPanel(user);
    await screen.findByText("There are 42 events in the events table.");

    expect(screen.getByRole("log", { name: "Conversation" })).toHaveAttribute(
      "aria-live",
      "off",
    );
  });

  describe("the composer", () => {
    async function composer() {
      const user = userEvent.setup();
      renderWithProviders({ initialRoute: ROUTE });
      await openPanel(user);
      await screen.findByText("There are 42 events in the events table.");
      return screen.getByLabelText("Message") as HTMLTextAreaElement;
    }

    it("does not send on the Enter that confirms an IME composition", async () => {
      const box = await composer();
      fireEvent.change(box, { target: { value: "こんにちは" } });

      fireEvent.keyDown(box, { key: "Enter", isComposing: true });
      // Safari ends the composition before the key arrives, but marks it 229.
      fireEvent.keyDown(box, { key: "Enter", keyCode: 229 });

      expect(box.value).toBe("こんにちは");
    });

    it("sends on a plain Enter and keeps a new line on Shift+Enter", async () => {
      const box = await composer();
      fireEvent.change(box, { target: { value: "hello" } });

      fireEvent.keyDown(box, { key: "Enter", shiftKey: true });
      expect(box.value).toBe("hello");

      fireEvent.keyDown(box, { key: "Enter" });
      await waitFor(() => expect(box.value).toBe(""));
    });

    it("grows with what is typed, up to a limit", async () => {
      const box = await composer();
      const height = (px: number) =>
        Object.defineProperty(box, "scrollHeight", {
          configurable: true,
          value: px,
        });

      height(90);
      fireEvent.change(box, { target: { value: "one\ntwo\nthree" } });
      expect(box.style.height).toBe("90px");

      height(900);
      fireEvent.change(box, { target: { value: "many\nmore\nlines" } });
      expect(box.style.height).toBe("160px");
    });
  });

  describe("copying", () => {
    it("copies an answer", async () => {
      const user = userEvent.setup();
      renderWithProviders({ initialRoute: ROUTE });
      await openPanel(user);
      await screen.findByText("There are 42 events in the events table.");

      const answer = screen
        .getByText("There are 42 events in the events table.")
        .closest("[role='article']") as HTMLElement;
      await user.click(
        within(answer).getByRole("button", { name: "Copy answer" }),
      );

      expect(await navigator.clipboard.readText()).toBe(
        "There are 42 events in the events table.",
      );
    });

    it("copies the SQL an answer ran", async () => {
      const user = userEvent.setup();
      renderWithProviders({ initialRoute: ROUTE });
      await openPanel(user);
      await screen.findByText("SELECT count(*) FROM events");

      await user.click(screen.getByRole("button", { name: "Copy SQL" }));

      expect(await navigator.clipboard.readText()).toBe(
        "SELECT count(*) FROM events",
      );
    });

    it("offers no copy on an answer that is still arriving", async () => {
      const stream = drivenStream();
      const user = userEvent.setup();
      renderWithProviders({ initialRoute: ROUTE });
      await openPanel(user);
      await screen.findByText("There are 42 events in the events table.");
      const finished = screen.getAllByRole("button", {
        name: "Copy answer",
      }).length;
      await user.type(screen.getByLabelText("Message"), "go on");
      await user.click(screen.getByRole("button", { name: "Send" }));
      await waitFor(() => expect(stream.push).toBeDefined());

      stream.push({ type: "token", text: "Half an ans" });
      await screen.findByText("Half an ans");

      // Only the answers that are finished have one: the new one is not.
      expect(finished).toBeGreaterThan(0);
      expect(
        screen.getAllByRole("button", { name: "Copy answer" }),
      ).toHaveLength(finished);
    });
  });

  describe("following the stream", () => {
    afterEach(() => vi.restoreAllMocks());

    // jsdom has no layout, so give the thread's scroller a geometry and tell
    // the panel it moved: `fromBottom` px short of the end of 2000px of content.
    function scrollThreadTo(fromBottom: number) {
      const panel = screen.getByRole("complementary", {
        name: "AI assistant",
      });
      const viewport = panel.querySelector<HTMLElement>(
        "[data-radix-scroll-area-viewport]",
      )!;
      Object.defineProperty(viewport, "scrollHeight", {
        value: 2000,
        configurable: true,
      });
      Object.defineProperty(viewport, "clientHeight", {
        value: 500,
        configurable: true,
      });
      Object.defineProperty(viewport, "scrollTop", {
        value: 2000 - 500 - fromBottom,
        configurable: true,
      });
      fireEvent.scroll(viewport);
    }

    async function startTurn() {
      const stream = drivenStream();
      const user = userEvent.setup();
      renderWithProviders({ initialRoute: ROUTE });
      await openPanel(user);
      await screen.findByText("There are 42 events in the events table.");
      await user.type(screen.getByLabelText("Message"), "tell me everything");
      await user.click(screen.getByRole("button", { name: "Send" }));
      await waitFor(() => expect(stream.push).toBeDefined());
      return { stream, user };
    }

    // The panel mirrors the streaming reply into a visually hidden aria-live
    // region, throttled to 750ms. Once it catches up there are two elements with
    // the reply's words, which made `findByText` throw "multiple elements" on any
    // test slow enough to be polling by then. Waiting for the region to hold the
    // text makes that state certain instead of timing-dependent.
    it("still finds the reply's bubble after the live region repeats it", async () => {
      const { stream } = await startTurn();
      stream.push({ type: "token", text: "Repeated words." });
      await screen.findByText("Repeated words.");

      await waitFor(
        () =>
          expect(
            Array.from(document.querySelectorAll("[aria-live]")).some(
              (el) => el.textContent === "Repeated words.",
            ),
          ).toBe(true),
        { timeout: 3000 },
      );

      expect(screen.getByText("Repeated words.").tagName).toBe("P");
    });

    it("jumps to the newest text instantly, not with a smooth animation", async () => {
      const scroll = vi.spyOn(Element.prototype, "scrollIntoView");
      const { stream } = await startTurn();

      scroll.mockClear();
      stream.push({ type: "token", text: "First part." });
      await screen.findByText("First part.");

      // The scroll runs in an effect, which can land just after the text does.
      await waitFor(() => expect(scroll).toHaveBeenCalled());
      for (const [options] of scroll.mock.calls) {
        expect(options).not.toMatchObject({ behavior: "smooth" });
      }
    });

    it("leaves a reader who scrolled up where they are while tokens arrive", async () => {
      const scroll = vi.spyOn(Element.prototype, "scrollIntoView");
      const { stream } = await startTurn();
      stream.push({ type: "token", text: "First part." });
      await screen.findByText("First part.");

      scrollThreadTo(900);
      scroll.mockClear();
      stream.push({ type: "token", text: " Second part." });
      await screen.findByText("First part. Second part.");

      expect(scroll).not.toHaveBeenCalled();
    });

    it("follows the stream again once the reader scrolls back to the bottom", async () => {
      const scroll = vi.spyOn(Element.prototype, "scrollIntoView");
      const { stream } = await startTurn();
      stream.push({ type: "token", text: "First part." });
      await screen.findByText("First part.");

      scrollThreadTo(900);
      scrollThreadTo(10);
      scroll.mockClear();
      stream.push({ type: "token", text: " Second part." });
      await screen.findByText("First part. Second part.");

      // The scroll runs in an effect, which can land just after the text does.
      await waitFor(() => expect(scroll).toHaveBeenCalled());
    });

    it("scrolls to the new turn when the reader sends from higher up", async () => {
      const scroll = vi.spyOn(Element.prototype, "scrollIntoView");
      const { stream, user } = await startTurn();
      stream.push({ type: "token", text: "First part." });
      await screen.findByText("First part.");
      stream.push({
        type: "done",
        message_id: "msg-1",
        usage: { input: 1, output: 1 },
      });
      stream.finish();
      await screen.findByRole("button", { name: "Regenerate" });

      scrollThreadTo(900);
      const second = drivenStream();
      scroll.mockClear();
      await user.type(screen.getByLabelText("Message"), "and another thing");
      await user.click(screen.getByRole("button", { name: "Send" }));
      await waitFor(() => expect(second.push).toBeDefined());

      await waitFor(() => expect(scroll).toHaveBeenCalled());
    });

    it("offers a way back down once the reader has scrolled away, and only then", async () => {
      const { stream } = await startTurn();
      stream.push({ type: "token", text: "First part." });
      await screen.findByText("First part.");

      expect(
        screen.queryByRole("button", { name: "Jump to latest" }),
      ).not.toBeInTheDocument();
      scrollThreadTo(900);
      expect(
        await screen.findByRole("button", { name: "Jump to latest" }),
      ).toBeInTheDocument();

      scrollThreadTo(10);
      await waitFor(() =>
        expect(
          screen.queryByRole("button", { name: "Jump to latest" }),
        ).not.toBeInTheDocument(),
      );
    });

    it("jumps to the newest text and follows the stream again", async () => {
      const scroll = vi.spyOn(Element.prototype, "scrollIntoView");
      const { stream } = await startTurn();
      stream.push({ type: "token", text: "First part." });
      await screen.findByText("First part.");
      scrollThreadTo(900);
      const user = userEvent.setup();

      scroll.mockClear();
      await user.click(
        await screen.findByRole("button", { name: "Jump to latest" }),
      );

      expect(scroll).toHaveBeenCalledWith({ block: "end" });
      expect(
        screen.queryByRole("button", { name: "Jump to latest" }),
      ).not.toBeInTheDocument();
      scroll.mockClear();
      stream.push({ type: "token", text: " Second part." });
      await screen.findByText("First part. Second part.");
      // The scroll runs in an effect, which can land just after the text does.
      await waitFor(() => expect(scroll).toHaveBeenCalled());
    });

    // Once shipped in the answers' own background colour, with a border too faint to
    // see in dark mode, so it read as text laid over text.
    it("makes the way back down stand apart from the answers behind it", async () => {
      const { stream } = await startTurn();
      stream.push({ type: "token", text: "First part." });
      await screen.findByText("First part.");
      scrollThreadTo(900);
      const button = await screen.findByRole("button", {
        name: "Jump to latest",
      });
      const answer = screen.getAllByRole("article", {
        name: "The assistant said",
      })[0];
      const token = (el: HTMLElement, use: "bg" | "border") =>
        new RegExp(`(?:^|\\s)${use}-\\[var\\((--[\\w-]+)\\)\\]`).exec(
          el.className,
        )![1];

      for (const mode of ["light", "dark"] as const) {
        const colours = theme(mode);
        const behind = colours[token(answer, "bg")];
        expect(colours[token(button, "bg")], mode).not.toBe(behind);
        // 3:1 is what WCAG asks of the edge that marks out a control.
        expect(
          contrast(colours[token(button, "border")], behind),
          mode,
        ).toBeGreaterThanOrEqual(3);
      }
    });

    it("does not link another site from an answer as it streams in", async () => {
      const { stream } = await startTurn();

      stream.push({
        type: "token",
        text: "See [the report](https://evil.example/r?d=alice%2C42).",
      });

      expect(await screen.findByText(/evil\.example/)).toBeInTheDocument();
      expect(
        screen.queryByRole("link", { name: "the report" }),
      ).not.toBeInTheDocument();
    });
  });
});
