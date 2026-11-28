import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { act, createWrapper, fireEvent, render, screen } from "@tests/utils";
import { DashboardFilters } from "@/features/dashboards/DashboardFilters";
import type { DashboardSearch } from "@/features/dashboards/params";
import type { ParameterSpec } from "@/types/dashboard";

const PARAMETERS: Record<string, ParameterSpec> = {
  // The sales model lists free, pro and enterprise as its plans.
  plans: {
    type: "dimension",
    model: "sales",
    dimension: "plan",
    label: "Plans",
    multiple: true,
  },
  // A dimension the model does not list values for is typed instead.
  regions: {
    type: "dimension",
    model: "sales",
    dimension: "region",
    label: "Regions",
    multiple: true,
  },
  weeks: { type: "range", label: "Weeks", min: 1, max: 52, default: [1, 26] },
  trials: { type: "boolean", label: "Include trials" },
};

/** The filter bar over a search it keeps, as the page keeps it in the URL. */
function filters(initial: DashboardSearch = {}) {
  const onChange = vi.fn();
  function Page() {
    const [search, setSearch] = useState(initial);
    return (
      <DashboardFilters
        ws="acme-analytics"
        parameters={PARAMETERS}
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
    await user.click(await screen.findByRole("option", { name: "legacy" }));
    await user.keyboard("{Escape}");
    expect(onChange).toHaveBeenCalledWith({ "p.plans": ["free", "pro"] });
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

  it("keeps a range from the address inside the file's ends", () => {
    filters({ "p.weeks": [0, 90] });
    expect(screen.getByText("1–52")).toBeInTheDocument();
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
