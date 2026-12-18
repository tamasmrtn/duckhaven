import { describe, expect, it } from "vitest";
import {
  clockStep,
  niceDomain,
  niceStep,
  pinnedAxis,
  stepTicks,
  ticksWithin,
} from "@/features/dashboards/scale";

describe("niceStep", () => {
  it("picks 1, 2, 2.5 or 5 times a power of ten", () => {
    expect(niceStep(100)).toBe(25);
    expect(niceStep(7)).toBe(2);
    expect(niceStep(0.9)).toBe(0.25);
    expect(niceStep(3600)).toBe(1000);
  });

  it("falls back to 1 for a span with nothing in it", () => {
    expect(niceStep(0)).toBe(1);
    expect(niceStep(Number.NaN)).toBe(1);
  });
});

describe("niceDomain", () => {
  it("fits the values, not zero", () => {
    // Wait times sit far from zero; a zero-based axis flattens every line.
    expect(niceDomain(81.2, 99.7)).toEqual({ domain: [80, 100], step: 5 });
  });

  it("reaches zero when the values come close to it", () => {
    expect(niceDomain(5, 95).domain).toEqual([0, 100]);
  });

  it("spans negative values", () => {
    expect(niceDomain(-3.2, 4.1)).toEqual({ domain: [-4, 6], step: 2 });
  });

  it("gives a line that bottoms out on a step a step of room below it", () => {
    // 50 is both the lowest value and a step, so a line there would lie on the axis.
    expect(niceDomain(50, 200).domain).toEqual([0, 200]);
    expect(niceDomain(80, 100).domain).toEqual([75, 100]);
    // Never below the floor of values that are not negative.
    expect(niceDomain(0, 40).domain[0]).toBe(0);
    // A value off the step keeps the axis where it was.
    expect(niceDomain(81.2, 99.7).domain).toEqual([80, 100]);
  });

  it("gives a flat line room either side", () => {
    expect(niceDomain(100, 100).domain).toEqual([90, 110]);
    // A count that never goes negative gets no negative range.
    expect(niceDomain(0, 0).domain).toEqual([0, 1]);
  });
});

describe("clockStep", () => {
  it("steps in the seconds, minutes and hours a clock reads", () => {
    // Wait times from 78 to 102 seconds: every 10 s.
    expect(clockStep(24)).toBe(10);
    expect(clockStep(200)).toBe(60);
    expect(clockStep(1000)).toBe(300);
    expect(clockStep(20_000)).toBe(7200);
  });

  it("steps a second's fractions like any number, and days in whole days", () => {
    expect(clockStep(2)).toBe(0.5);
    expect(clockStep(10 * 86400)).toBe(2.5 * 86400);
  });

  it("gives a clock axis a domain on those steps", () => {
    // 0:30, 1:00 … never the 25 s steps a plain number would take.
    expect(niceDomain(40, 130, { clock: true })).toEqual({
      domain: [30, 150],
      step: 30,
    });
    expect(niceDomain(40, 130).step).toBe(25);
  });
});

describe("stepTicks", () => {
  it("puts a tick at every step", () => {
    expect(stepTicks([80, 100], 5)).toEqual([80, 85, 90, 95, 100]);
  });

  it("leaves no float noise in a tick", () => {
    expect(stepTicks([0.1, 0.3], 0.1)).toEqual([0.1, 0.2, 0.3]);
  });
});

describe("ticksWithin", () => {
  it("puts round ticks between the ends of an axis drawn edge to edge", () => {
    expect(ticksWithin(1, 12, { whole: true })).toEqual([2, 4, 6, 8, 10, 12]);
    expect(ticksWithin(1, 71, { whole: true })).toEqual([
      10, 20, 30, 40, 50, 60, 70,
    ]);
  });

  it("never steps a whole-number axis by less than one", () => {
    expect(ticksWithin(1, 3, { whole: true })).toEqual([1, 2, 3]);
    expect(ticksWithin(0, 1)).toEqual([0, 0.2, 0.4, 0.6, 0.8, 1]);
  });

  it("steps a whole-number axis by whole numbers", () => {
    expect(ticksWithin(10, 30, { whole: true })).toEqual([
      10, 12, 14, 16, 18, 20, 22, 24, 26, 28, 30,
    ]);
    expect(ticksWithin(10, 30)).toEqual([
      10, 12.5, 15, 17.5, 20, 22.5, 25, 27.5, 30,
    ]);
  });

  it("puts one tick on an axis with one value", () => {
    expect(ticksWithin(7, 7, { whole: true })).toEqual([7]);
  });
});

describe("ticksWithin with a step from the file", () => {
  it("ticks every step it is given", () => {
    expect(ticksWithin(1, 12, { whole: true, step: 5 })).toEqual([5, 10]);
    expect(ticksWithin(0.1, 0.3, { step: 0.1 })).toEqual([0.1, 0.2, 0.3]);
  });

  it("falls back to round steps when the step would crowd the axis", () => {
    expect(ticksWithin(1, 71, { whole: true, step: 0.1 })).toEqual([
      10, 20, 30, 40, 50, 60, 70,
    ]);
  });
});

describe("pinnedAxis", () => {
  const fit = { domain: [70, 110] as [number, number], step: 10 };

  it("keeps the fit and its steps when nothing is pinned but the step", () => {
    expect(pinnedAxis(fit, { tick_interval: 20 })).toEqual({
      domain: [70, 110],
      ticks: [80, 100],
    });
  });

  it("ends where the file says, ticking on round steps inside", () => {
    expect(pinnedAxis(fit, { min: 75, max: 95 })).toEqual({
      domain: [75, 95],
      ticks: [75, 80, 85, 90, 95],
    });
    expect(pinnedAxis(fit, { min: 75 }).domain).toEqual([75, 110]);
  });

  it("keeps a pin past the data's other end, with a step of room", () => {
    expect(pinnedAxis(fit, { min: 120 }).domain).toEqual([120, 130]);
    expect(pinnedAxis(fit, { max: 60 }).domain).toEqual([50, 60]);
  });

  it("steps a pinned clock axis in clock units", () => {
    expect(pinnedAxis(fit, { min: 60, max: 180 }, true).ticks).toEqual([
      60, 90, 120, 150, 180,
    ]);
  });
});
