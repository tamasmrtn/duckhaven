import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { act, createWrapper, fireEvent, render, screen } from "@tests/utils";
import { DashboardFilters } from "@/features/dashboards/DashboardFilters";
import type { DashboardSearch } from "@/features/dashboards/params";
import type { ParameterSpec, RunParameter } from "@/types/dashboard";

const PARAMETERS: Record<string, ParameterSpec> = {
  plans: {
    type: "dimension",
    model: "sales",
    dimension: "plan",
    label: "Plans",
    multiple: true,
  },
  // The viewer may not read its values, so they are typed instead.
  regions: {
    type: "dimension",
    model: "sales",
    dimension: "region",
    label: "Regions",
    multiple: true,
  },
  weeks: { type: "range", label: "Weeks", min: 1, max: 52, default: [1, 26] },
  trials: { type: "boolean", label: "Include trials" },
  season: {
    type: "select",
    label: "Season",
    required: true,
    options: { sql: "SELECT key AS value, name AS label FROM seasons" },
  },
  store: {
    type: "select",
    label: "Store",
    options: { sql: "SELECT id AS value FROM stores" },
  },
};

const list = (
  name: string,
  options: RunParameter["options"],
  more: Partial<RunParameter> = {},
): RunParameter => ({
  type: "parameter",
  name,
  state: "ok",
  options,
  bounds: null,
  truncated: false,
  ...more,
});

/** What a run lists: the values the viewer may read, as the server sends them. */
const LISTS: Record<string, RunParameter> = {
  plans: list("plans", [
    { value: "free" },
    { value: "pro" },
    { value: "enterprise" },
  ]),
  regions: list("regions", null, { state: "no_access" }),
  season: list(
    "season",
    [
      { value: 3, label: "Summer" },
      { value: 2, label: "Spring" },
    ],
    { value: 3 },
  ),
  store: list("store", [{ value: "s1" }, { value: "s2" }], { truncated: true }),
};

/** The filter bar over a search it keeps, as the page keeps it in the URL. */
function filters(
  initial: DashboardSearch = {},
  lists: Record<string, RunParameter> = LISTS,
) {
  const onChange = vi.fn();
  function Page() {
    const [search, setSearch] = useState(initial);
    return (
      <DashboardFilters
        ws="acme-analytics"
        parameters={PARAMETERS}
        lists={lists}
        search={search}
        onChange={(next) => {
          onChange(next);
          setSearch(next);
        }}
      />
    );
  }
  render(<Page />, { wrapper: createWrapper().wrapper });
  return onChange;
}

describe("DashboardFilters", () => {
  it("picks several values from a list, and applies them once it closes", async () => {
    const user = userEvent.setup();
    const onChange = filters();
    await user.click(await screen.findByRole("combobox", { name: "Plans" }));
    await user.click(await screen.findByRole("option", { name: "pro" }));
    await user.click(screen.getByRole("option", { name: "enterprise" }));
    expect(screen.getByRole("option", { name: "pro" })).toHaveAttribute(
      "aria-checked",
      "true",
    );
    // Ticking runs nothing; closing the list does, once.
    expect(onChange).not.toHaveBeenCalled();
    expect(screen.getByRole("combobox", { name: "Plans" })).toHaveTextContent(
      "pro, enterprise",
    );

    await user.keyboard("{Escape}");
    expect(onChange).toHaveBeenCalledTimes(1);
    expect(onChange).toHaveBeenCalledWith({ "p.plans": ["pro", "enterprise"] });
  });

  it("names how many values are chosen past two, and keeps one the list lacks", async () => {
    const user = userEvent.setup();
    const onChange = filters({ "p.plans": ["free", "pro", "legacy"] });
    const trigger = await screen.findByRole("combobox", { name: "Plans" });
    expect(trigger).toHaveTextContent("3 selected");

    await user.click(trigger);
    // One the list does not offer is applied as given, and says so.
    const legacy = await screen.findByRole("option", { name: /legacy/ });
    expect(legacy).toHaveTextContent("legacy not offered");
    await user.click(legacy);
    await user.keyboard("{Escape}");
    expect(onChange).toHaveBeenCalledWith({ "p.plans": ["free", "pro"] });
  });

  it("says a list is loading until the run lists it", async () => {
    const user = userEvent.setup();
    filters({}, {});
    await user.click(screen.getByRole("combobox", { name: "Plans" }));
    expect(await screen.findByText("Loading…")).toBeInTheDocument();
    // A required select with no value yet waits for the first option.
    expect(screen.getByRole("combobox", { name: "Season" })).toHaveTextContent(
      "Loading…",
    );
  });

  it("shows the option a required select took, by its label, and offers no All", async () => {
    const user = userEvent.setup();
    const onChange = filters();
    const season = screen.getByRole("combobox", { name: "Season" });
    expect(season).toHaveTextContent("Summer");

    await user.click(season);
    expect(screen.queryByRole("option", { name: "All" })).toBeNull();
    // Search finds an option by its label.
    await user.type(screen.getByPlaceholderText("Search…"), "spr");
    expect(screen.queryByRole("option", { name: "Summer" })).toBeNull();
    await user.click(screen.getByRole("option", { name: "Spring" }));
    // One value applies at once, as the option's own value.
    expect(onChange).toHaveBeenLastCalledWith({ "p.season": 2 });
  });

  it("says when a list holds only its first thousand", async () => {
    const user = userEvent.setup();
    const onChange = filters();
    await user.click(screen.getByRole("combobox", { name: "Store" }));
    expect(
      screen.getByText("The first 1,000 values; search finds only these."),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("option", { name: "s2" }));
    expect(onChange).toHaveBeenLastCalledWith({ "p.store": "s2" });
  });

  it("types one value where the viewer may not read the list", async () => {
    const user = userEvent.setup();
    const onChange = filters(
      {},
      { ...LISTS, store: list("store", null, { state: "no_access" }) },
    );
    await user.type(
      screen.getByRole("textbox", { name: "Store" }),
      "s9{Enter}",
    );
    expect(onChange).toHaveBeenLastCalledWith({ "p.store": "s9" });
  });

  it("types values one at a time where there is no list", async () => {
    const user = userEvent.setup();
    const onChange = filters({ "p.regions": ["EU"] });
    await user.type(
      screen.getByRole("textbox", { name: "Add a value to Regions" }),
      " US {Enter}",
    );
    expect(onChange).toHaveBeenLastCalledWith({ "p.regions": ["EU", "US"] });

    await user.click(screen.getByRole("button", { name: "Remove EU" }));
    expect(onChange).toHaveBeenLastCalledWith({ "p.regions": ["US"] });
    // Taking out the last value filters nothing, as the file's default does.
    await user.click(screen.getByRole("button", { name: "Remove US" }));
    expect(onChange).toHaveBeenLastCalledWith({});
  });

  it("moves a range's end with the keyboard, and leaves the URL at the default", () => {
    const onChange = filters({ "p.weeks": [1, 27] });
    expect(screen.getByText("1–27")).toBeInTheDocument();
    // The slider sits behind the filter's button, like a list's options.
    fireEvent.click(screen.getByRole("button", { name: "Weeks" }));
    const to = screen.getByRole("slider", { name: "Weeks, to" });
    expect(to).toHaveAttribute("aria-valuenow", "27");

    act(() => to.focus());
    fireEvent.keyDown(to, { key: "ArrowRight" });
    expect(onChange).toHaveBeenLastCalledWith({ "p.weeks": [1, 28] });
    expect(screen.getByText("1–28")).toBeInTheDocument();
    fireEvent.keyDown(to, { key: "ArrowLeft" });
    fireEvent.keyDown(to, { key: "ArrowLeft" });
    // [1, 26] is what the file sets.
    expect(onChange).toHaveBeenLastCalledWith({});
    expect(screen.getByText("1–26")).toBeInTheDocument();

    // A reset moves the thumbs back, though a key moved them last.
    fireEvent.keyDown(to, { key: "ArrowRight" });
    fireEvent.click(screen.getByRole("button", { name: "Reset filters" }));
    expect(screen.getByText("1–26")).toBeInTheDocument();
  });

  it("offers Reset filters as a 28px control in 12px type, like the filters beside it", () => {
    filters({ "p.weeks": [1, 27] });

    const reset = screen.getByRole("button", { name: "Reset filters" });
    expect(reset).toHaveClass("h-7", "text-xs");
  });

  it("keeps a range from the address inside the file's ends", () => {
    filters({ "p.weeks": [0, 90] });
    expect(screen.getByText("1–52")).toBeInTheDocument();
  });

  it("takes a range's ends typed, kept inside its bounds and in order", async () => {
    const user = userEvent.setup();
    const onChange = filters({ "p.weeks": [4, 40] });
    await user.click(screen.getByRole("button", { name: "Weeks" }));
    const from = screen.getByRole("spinbutton", { name: "Weeks, from" });
    const to = screen.getByRole("spinbutton", { name: "Weeks, to" });
    expect(from).toHaveValue(4);
    expect(to).toHaveValue(40);

    await user.clear(to);
    await user.type(to, "30{Enter}");
    expect(onChange).toHaveBeenLastCalledWith({ "p.weeks": [4, 30] });
    expect(screen.getByText("4–30")).toBeInTheDocument();

    // Past the range's end, an end stops at it; past the other end, at that.
    await user.clear(to);
    await user.type(to, "99{Enter}");
    expect(onChange).toHaveBeenLastCalledWith({ "p.weeks": [4, 52] });
    await user.clear(from);
    await user.type(from, "60");
    await user.tab();
    expect(onChange).toHaveBeenLastCalledWith({ "p.weeks": [52, 52] });

    // What is not a number goes back to what the range holds.
    const calls = onChange.mock.calls.length;
    await user.clear(from);
    await user.type(from, "{Enter}");
    expect(onChange).toHaveBeenCalledTimes(calls);
    expect(from).toHaveValue(52);
  });

  it("narrows a range to the bounds the run sent", () => {
    const onChange = filters(
      { "p.weeks": [4, 40] },
      { weeks: list("weeks", null, { bounds: { min: 2, max: 30 } }) },
    );
    expect(screen.getByText("4–30")).toHaveAttribute(
      "title",
      "Weeks runs from 2 to 30 here.",
    );
    fireEvent.click(screen.getByRole("button", { name: "Weeks" }));
    // The open filter says so too, beside the ends the slider runs between.
    expect(screen.getByText("Weeks runs from 2 to 30 here.")).toBeVisible();
    const to = screen.getByRole("slider", { name: "Weeks, to" });
    expect(to).toHaveAttribute("aria-valuemax", "30");

    act(() => to.focus());
    fireEvent.keyDown(to, { key: "ArrowLeft" });
    expect(onChange).toHaveBeenLastCalledWith({ "p.weeks": [4, 29] });
  });

  it("turns a switch on, and off again to the default", async () => {
    const user = userEvent.setup();
    const onChange = filters();
    await user.click(screen.getByRole("checkbox", { name: "Include trials" }));
    expect(onChange).toHaveBeenLastCalledWith({ "p.trials": true });
  });

  it("takes a switch out of the URL when it goes back to the default", async () => {
    const user = userEvent.setup();
    const onChange = filters({ "p.trials": true });
    const box = screen.getByRole("checkbox", { name: "Include trials" });
    expect(box).toBeChecked();
    await user.click(box);
    expect(onChange).toHaveBeenLastCalledWith({});
  });
});

describe("a window picked by its dates", () => {
  const PERIOD: Record<string, ParameterSpec> = {
    period: {
      type: "time_range",
      label: "Period",
      default: "last_30_days",
    },
  };
  function bar(initial: DashboardSearch = {}) {
    const onChange = vi.fn();
    function Page() {
      const [search, setSearch] = useState(initial);
      return (
        <DashboardFilters
          ws="acme-analytics"
          parameters={PERIOD}
          search={search}
          onChange={(next) => {
            onChange(next);
            setSearch(next);
          }}
        />
      );
    }
    render(<Page />);
    return onChange;
  }

  it("applies both days once they make a window", async () => {
    const user = userEvent.setup();
    const onChange = bar();

    await user.click(screen.getByRole("combobox", { name: "Period" }));
    await user.click(screen.getByRole("option", { name: "Custom range…" }));
    expect(onChange).not.toHaveBeenCalled();
    const from = screen.getByLabelText("Period from");
    const to = screen.getByLabelText("Period to");

    fireEvent.change(from, { target: { value: "2026-02-10" } });
    fireEvent.change(to, { target: { value: "2026-02-01" } });
    fireEvent.blur(to);
    expect(screen.getByRole("alert")).toHaveTextContent(
      "The first day is after the last.",
    );
    expect(onChange).not.toHaveBeenCalled();

    fireEvent.change(to, { target: { value: "2026-02-28" } });
    fireEvent.keyDown(to, { key: "Enter" });
    expect(onChange).toHaveBeenLastCalledWith({
      "p.period": "2026-02-10..2026-02-28",
    });
  });

  it("shows the window the address holds, and a chip for each filter", async () => {
    const user = userEvent.setup();
    const onChange = bar({
      "p.period": "2026-01-01..2026-01-31",
      "x.sales.stores.country": ["NL", "DE"],
    });

    expect(screen.getByRole("combobox", { name: "Period" })).toHaveTextContent(
      "2026-01-01 to 2026-01-31",
    );
    expect(screen.getByLabelText("Period from")).toHaveValue("2026-01-01");

    await user.click(
      screen.getByRole("button", { name: "Remove the filter country: NL, DE" }),
    );
    expect(onChange).toHaveBeenLastCalledWith({
      "p.period": "2026-01-01..2026-01-31",
    });
  });
});
