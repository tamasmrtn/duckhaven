import { useLayoutEffect } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@tests/utils";
import { chartIn, created } from "@tests/charts";
import { EChart } from "@/features/dashboards/charts/EChart";

const OPTION = { series: [{ id: "a", type: "line", data: [1, 2] }] };

function drawn() {
  const view = render(<EChart option={OPTION} />);
  const chart = chartIn(view.container);
  // Where ECharts listens: an element of its own inside the host.
  const canvas = chart.host.appendChild(document.createElement("div"));
  return { ...view, chart, canvas };
}

/** The events of one name that reached ECharts' element. */
function heard(canvas: Element, name: string) {
  const listener = vi.fn();
  canvas.addEventListener(name, listener);
  return listener;
}

function touch(target: Element, name: string, ...at: [number, number][]) {
  const event = new Event(name, { bubbles: true, cancelable: true });
  Object.defineProperty(event, "touches", {
    value: at.map(([clientX, clientY]) => ({ clientX, clientY })),
  });
  target.dispatchEvent(event);
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("EChart", () => {
  it("answers a click with the handler of the render on screen", () => {
    const before = vi.fn();
    const after = vi.fn();
    // Clicks as its commit lands, ahead of any effect put off until later.
    function Click({ now }: { now: boolean }) {
      useLayoutEffect(() => {
        if (now) chartIn(document.body).pointer("click", 0);
      }, [now]);
      return null;
    }
    const view = (onClick: () => void, now: boolean) => (
      <>
        <EChart option={OPTION} events={{ onClick }} />
        <Click now={now} />
      </>
    );

    const { rerender } = render(view(before, false));
    rerender(view(after, true));

    expect(after).toHaveBeenCalledOnce();
    expect(before).not.toHaveBeenCalled();
  });

  it("keeps a plain wheel for the page, and gives Ctrl and Cmd ones to the chart", () => {
    const { canvas } = drawn();
    const wheel = heard(canvas, "wheel");
    const turn = (init: WheelEventInit) =>
      canvas.dispatchEvent(new WheelEvent("wheel", { bubbles: true, ...init }));

    turn({ deltaY: 100 });
    expect(wheel).not.toHaveBeenCalled();
    turn({ deltaY: 100, ctrlKey: true });
    turn({ deltaY: 100, metaKey: true });
    expect(wheel).toHaveBeenCalledTimes(2);
  });

  it("keeps a swipe up or down for the page, and gives a sideways one to the chart", () => {
    const { canvas } = drawn();
    const moved = heard(canvas, "touchmove");

    touch(canvas, "touchstart", [100, 100]);
    touch(canvas, "touchmove", [101, 101]);
    touch(canvas, "touchmove", [105, 140]);
    // Once it is a scroll it stays one, however it wanders.
    touch(canvas, "touchmove", [200, 150]);
    expect(moved).not.toHaveBeenCalled();

    touch(canvas, "touchstart", [100, 100]);
    touch(canvas, "touchmove", [140, 105]);
    touch(canvas, "touchmove", [145, 180]);
    expect(moved).toHaveBeenCalledTimes(2);

    // Two fingers pinch.
    touch(canvas, "touchstart", [100, 100], [120, 100]);
    touch(canvas, "touchmove", [90, 60], [130, 140]);
    expect(moved).toHaveBeenCalledTimes(3);
  });

  it("puts the tooltip away when the page scrolls under it", () => {
    const { chart } = drawn();
    const scroll = () => document.dispatchEvent(new Event("scroll"));

    scroll();
    expect(chart.dispatchAction).not.toHaveBeenCalled();
    chart.pointer("mousemove", 1);
    scroll();
    scroll();
    expect(chart.dispatchAction.mock.calls).toEqual([[{ type: "hideTip" }]]);
  });

  it("draws a chart not yet scrolled to when the page is printed", () => {
    vi.stubGlobal(
      "IntersectionObserver",
      class {
        observe() {}
        disconnect() {}
      },
    );
    const { container } = render(<EChart option={OPTION} />);
    expect(created).toHaveLength(0);

    window.dispatchEvent(new Event("beforeprint"));

    expect(chartIn(container).option.series[0].data).toEqual([1, 2]);
  });

  it("says a chart could not be loaded, and offers a reload", async () => {
    const loader = await import("@/features/dashboards/charts/loadEngine");
    vi.spyOn(loader, "loadedEngine").mockReturnValue(null);
    vi.spyOn(loader, "loadEngine").mockRejectedValue(new Error("offline"));

    render(<EChart option={OPTION} />);

    expect(
      await screen.findByText("This chart could not be loaded."),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Reload page" }),
    ).toBeInTheDocument();
  });

  it("asks for the engine again after a failed fetch", async () => {
    vi.resetModules();
    let offline = true;
    vi.doMock("@/features/dashboards/charts/engine", () => {
      if (offline) throw new Error("offline");
      return { init: vi.fn() };
    });
    const { loadEngine } =
      await import("@/features/dashboards/charts/loadEngine");

    await expect(loadEngine()).rejects.toThrow();
    offline = false;
    await expect(loadEngine()).resolves.toHaveProperty("init");
  });
});
