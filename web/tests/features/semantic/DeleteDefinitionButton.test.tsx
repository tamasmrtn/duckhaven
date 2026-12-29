import { describe, expect, it } from "vitest";
import userEvent from "@testing-library/user-event";
import { renderWithProviders, screen, waitFor } from "@tests/utils";

const SALES = "/acme-analytics/semantic/sales";

/**
 * Removing a definition is how a mistake gets fixed. The cases worth pinning are
 * the two where a plain delete would take something with it that the caller did
 * not ask to remove.
 */
describe("removing a definition", () => {
  it("removes a metric once the removal is confirmed", async () => {
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: SALES });
    await user.click(
      await screen.findByRole("button", { name: /remove metric revenue/i }),
    );

    await user.click(await screen.findByRole("button", { name: "Remove" }));

    await waitFor(() =>
      expect(
        screen.queryByRole("button", { name: /remove metric revenue/i }),
      ).not.toBeInTheDocument(),
    );
  });

  it("does not remove anything until it is confirmed", async () => {
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: SALES });
    await user.click(
      await screen.findByRole("button", { name: /remove metric revenue/i }),
    );

    await user.click(await screen.findByRole("button", { name: "Cancel" }));

    expect(
      await screen.findByRole("button", { name: /remove metric revenue/i }),
    ).toBeVisible();
  });

  it("states what removing a metric changes, as whole sentences", async () => {
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: SALES });
    await user.click(
      await screen.findByRole("button", { name: /remove metric revenue/i }),
    );

    expect(await screen.findByRole("dialog")).toHaveTextContent(
      "This removes revenue. Questions this metric answers today will fall back to hand-written SQL. The table it reads is not touched.",
    );
  });

  it("says a time axis in use will be refused, before the click", async () => {
    // Allowing it would leave a metric that looks merely unbound, which the
    // compiler answers on the dataset's default date instead.
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: SALES });
    await user.click(await screen.findByRole("tab", { name: /dimensions/i }));

    await user.click(
      await screen.findByRole("button", {
        name: /remove dimension event_time/i,
      }),
    );

    expect(
      await screen.findByText(/removal is refused while .* measured on this dimension/i),
    ).toBeVisible();
  });

  it("surfaces the server's refusal for a time axis still in use", async () => {
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: SALES });
    await user.click(await screen.findByRole("tab", { name: /dimensions/i }));
    await user.click(
      await screen.findByRole("button", {
        name: /remove dimension event_time/i,
      }),
    );

    await user.click(await screen.findByRole("button", { name: "Remove" }));

    expect(await screen.findByText(/measured on 'event_time'/i)).toBeVisible();
  });

  it("surfaces the server's refusal naming what still binds a dataset", async () => {
    // The list of dependents is advice the client cannot invent, so it has to
    // arrive verbatim rather than as "could not delete".
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: SALES });
    await user.click(await screen.findByRole("tab", { name: /datasets/i }));
    await user.click(
      await screen.findByRole("button", { name: /remove dataset events/i }),
    );

    await user.click(await screen.findByRole("button", { name: "Remove" }));

    expect(await screen.findByText(/still has/i)).toBeVisible();
    expect(await screen.findByText(/metric 'revenue'/i)).toBeVisible();
  });
});
