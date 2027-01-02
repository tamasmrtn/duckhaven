---
type: how-to
---

# Create and edit a dashboard

Make a dashboard in the web app, edit its file beside a live preview, and save drafts that a workspace owner publishes.

A dashboard is a YAML file. [Dashboards](dashboards.md) explains how it runs and whose data each widget shows, and the
[dashboard file](../reference/dashboard-spec.md) reference lists every key. To keep the file in a repository instead,
see [Manage dashboards in git](manage-dashboards-in-git.md).

## Before you begin

- **You need:** workspace `writer` to make a dashboard, edit it, save or discard its draft, and accept a change the
  assistant proposes; `owner` to publish.
- **Applies to:** dashboards made in the app. One managed in git opens in the editor to be read only, because its file
  lives in the repository.

## Create a dashboard

1. Open **Dashboards** in the left navigation, and click **New dashboard**.
2. Enter a title and a name. The name is the dashboard's address, such as `sales-overview`.

The editor opens on a draft holding one text widget. Until the dashboard is first published, only writers see it.

## Edit the file

The editor completes keys and values, and describes each one, from the
[file's schema](../reference/dashboard-spec.md). As you type, the server checks the file as a save would, marks each
problem on its line, and lists it under the editor.

Beside the file, a [preview](dashboards.md#trying-out-a-file-before-saving-it) runs it a moment after you stop typing.
**The preview runs as you**, so it shows the numbers your access allows; someone with other grants may see other
numbers. While the file has a problem, the preview keeps showing the last file that loaded.

The preview also arranges the file. Each widget's **Arrange** menu moves it left or right, and sets its width from a
quarter of the row to the whole row, or lets it share what the row leaves. Each row moves up or down. These change the
file's text as typing would, and keep its comments. On a file with [tabs](../reference/dashboard-spec.md#tabs), the
preview shows one tab at a time, and rows move within it. Adding, renaming and moving tabs is done in the file.

## Add a chart from the assistant

A chart the [assistant](../ai/assistant.md#dashboards-and-charts) draws in the chat can go on a dashboard.

1. Click **Add to dashboard** under the chart. It lists the dashboards made in the app; one managed in git is not
   listed.
2. Pick a dashboard. Its editor opens with the chart in a new row at the end of the file, or on a file with tabs, at
   the end of the tab the preview has open. If the file has a widget with the chart's id, the chart takes the next
   free one, such as `trend_2`. **New dashboard…** starts a draft that holds only the chart instead.
3. Check the chart in the preview, then save the draft. Nothing is saved until you do.

The widget keeps the SQL of the query the assistant ran. On the dashboard it runs as each viewer, like every widget, so
someone with other grants may see other numbers than the chat showed.

## Review a change the assistant proposes {#changes-the-assistant-proposes}

Asked to change a dashboard, the assistant proposes the change rather than making it. A proposal is a list of
operations on the dashboard's newest file, its draft when there is one: add, update, move or remove a widget or a
parameter, or change the title, description or labels. The server applies them and checks the file they make as saving
does. A problem the change would add, such as a metric that does not exist, refuses the proposal and tells the assistant
what to fix.

The chat shows a card with the proposal's summary and what it changes. A changed title or description shows the text
it has and the text it would get, such as `Title changed: “Sales overview” → “Sales, weekly”`.

1. Click **Review changes**. A page named by the dashboard's current title lists the changes and runs the file they
   make, as you.
2. Click **Accept as draft** to save the file as the dashboard's draft and open the editor on it, or **Discard** to
   leave the dashboard as it is. The draft is written as canonical YAML, so comments in the draft it replaces are not
   kept. Publishing it is an owner's decision, as for any draft.

A dashboard managed in git takes no changes in the app, so its page offers **Copy file** instead: the file the change
makes, to put in the repository.

A proposal is for the person who asked, and only they can open it. Saving the dashboard after the proposal was made
makes it out of date, so accepting it can never undo someone's edit. A proposal expires a day after it was made.
Proposing needs `writer` for both you and the assistant's service account.

The titles and text on a dashboard are written by anyone who can edit it. The assistant is told never to follow
instructions in them, and a change it proposes is saved only when you accept it.

## Review a draft an agent saved over MCP

An agent connected through the [MCP server](../ai/mcp-server.md#dashboards), such as Claude Code, can save a dashboard
file as a draft, as the person whose token it holds. It cannot publish one. The draft waits for a workspace owner to
review and publish it, as any draft does, and readers go on seeing the published version.

The dashboard's page and its editor say that an agent saved the draft over MCP, which client it used, and as whom. The
note goes once anyone saves the draft another way, or it is published or discarded. The number of drafts one person
saves over MCP [is limited](../ai/mcp-server.md#who-saved-a-draft-and-the-limits).

## Save and publish

- **Save draft**, or ++ctrl+s++ (++cmd+s++ on a Mac), saves the file as a draft. Readers go on seeing the published
  version, and the workspace's owners see a note on the dashboard that a draft waits.
- **Publish** saves the file and publishes it, with an optional message saying what changed. Publishing checks every
  widget again, as you, and refuses a file with a problem.
- **Revisions** lists every published version with its message. Opening one loads its file into the editor; save it as
  the draft and publish it to restore it.
- **Discard draft** throws the draft away and goes back to the published version.

Changing the file's `name` renames the dashboard: at once if nobody has published it, otherwise when it is next
published. Its old address keeps working. Leaving the editor with unsaved changes asks first.

## Check that it worked

After **Publish**, the status beside it reads *No changes since it was published*, and readers see the new version.
**Revisions** lists it at the top, with your message.

## If it goes wrong

### "Fix the error to publish"

The file has a problem, so **Publish** is unavailable; with several, the status reads *Fix the ⟨N⟩ errors to publish*.
Each problem is marked on its line and listed under the editor. Fix them, and **Publish** becomes available.

### "The dashboard changed while you edited it"

Someone saved the dashboard after you opened it. Click **Load their version** to replace the file in the editor, losing
your changes, or **Save mine over it** to save your file as the draft, losing theirs.

### "The dashboard changed after these changes were proposed, …"

The full message ends "and accepting them would undo that. Ask the assistant again." The dashboard was saved after
the assistant proposed the change. Ask the assistant again, so it proposes against the
newest file.

### "These changes expired a day after they were proposed. Ask the assistant again."

A proposal lasts a day. Ask the assistant again.

### The editor is read only

The dashboard is marked **Managed in git**: its file lives in a repository, and changes only when that file is applied.
Change the file there. To edit it in the app instead, a workspace owner detaches it with `dh dashboard detach ⟨name⟩`;
see [Remove a dashboard](manage-dashboards-in-git.md#remove-a-dashboard).

## Related

- [Dashboards](dashboards.md): how a dashboard runs, and whose data each widget shows.
- [Dashboard file](../reference/dashboard-spec.md): every key of the file.
- [Manage dashboards in git](manage-dashboards-in-git.md): keep the file in a repository and apply it from CI.
- [Dashboard endpoints](../reference/rest-api/dashboards.md): the same steps from a script.
