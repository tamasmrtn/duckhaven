/**
 * Axis scales a person would pick: steps of 1, 2, 2.5 or 5 times a power of
 * ten, and a range that starts and ends on a step.
 */

import type { AxisPin } from "@/types/dashboard";

/** The most ticks an axis draws; a finer step from the file gives way to a round one. */
export const MAX_TICKS = 50;

const MULTIPLES = [1, 2, 2.5, 5, 10];

/** The round step that cuts `span` into at most about `target` intervals. */
export function niceStep(span: number, target = 4): number {
  if (!(span > 0) || !Number.isFinite(span)) return 1;
  const raw = span / target;
  const power = 10 ** Math.floor(Math.log10(raw));
  const multiple = MULTIPLES.find((m) => m * power >= raw) ?? 10;
  return multiple * power;
}

/** Steps a clock reads well, in seconds: 10 s, 15 s, 1 min, 15 min, 1 h … */
const CLOCK_STEPS = [
  1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600,
  43200, 86400,
];

/**
 * The step for an axis of durations read as a clock. Under a second it steps
 * in tenths and hundredths like any number; past a day, in whole days.
 */
export function clockStep(span: number, target = 4): number {
  if (!(span > 0) || !Number.isFinite(span)) return 1;
  const raw = span / target;
  if (raw < 1) return niceStep(span, target);
  return (
    CLOCK_STEPS.find((step) => step >= raw) ??
    niceStep(span / 86400, target) * 86400
  );
}

/** `value` without the float noise a sum of steps picks up: 0.3, not 0.30000000000000004. */
function clean(value: number, step: number): number {
  const decimals = Math.max(0, Math.ceil(-Math.log10(step)) + 1);
  return Number(value.toFixed(decimals)) || 0;
}

/**
 * The range an axis draws to fit values from `min` to `max`, widened to the
 * nearest steps. A flat line gets room either side, a line that would lie on
 * the axis gets a step below it, and values that are never negative get no
 * negative range.
 */
export function niceDomain(
  min: number,
  max: number,
  { target = 4, clock = false }: { target?: number; clock?: boolean } = {},
): { domain: [number, number]; step: number } {
  const floor = min >= 0 ? 0 : -Infinity;
  const lowest = min;
  if (min === max) {
    const pad = min === 0 ? 1 : Math.abs(min) / 10;
    min -= pad;
    max += pad;
  }
  const step = (clock ? clockStep : niceStep)(max - min, target);
  let lo = Math.max(floor, Math.floor(min / step) * step);
  // A line that bottoms out exactly on the axis would be drawn over it and
  // lose its lowest stretch; give it a step of room below, down to the floor.
  if (lo === lowest && lo > floor) lo = Math.max(floor, lo - step);
  const hi = Math.ceil(max / step) * step;
  return { domain: [clean(lo, step), clean(hi, step)], step };
}

/** A tick at every step from one end of `domain` to the other. */
export function stepTicks([lo, hi]: [number, number], step: number): number[] {
  if (hi < lo) return [];
  const count = Math.round((hi - lo) / step);
  return Array.from({ length: count + 1 }, (_, i) =>
    clean(lo + i * step, step),
  );
}

/**
 * Round ticks inside `[min, max]`, for an axis drawn edge to edge such as a
 * week axis: 2, 4, 6 … 12 for weeks 1 to 12. `whole` keeps the step a whole
 * number, 1 or more: weeks 10 to 30 tick every 2, never every 2.5.
 */
export function ticksWithin(
  min: number,
  max: number,
  {
    target = 8,
    whole = false,
    step: asked,
  }: { target?: number; whole?: boolean; step?: number | null } = {},
): number[] {
  const step =
    asked && (max - min) / asked <= MAX_TICKS
      ? asked
      : whole
        ? Math.max(1, Math.floor(niceStep(max - min, target)))
        : niceStep(max - min, target);
  return inside(min, max, step);
}

/** The multiples of `step` from `min` to `max`, both ends included when on a step. */
function inside(min: number, max: number, step: number): number[] {
  // A whisker of slack, so 0.3 counts as a multiple of 0.1.
  const slack = 1e-9;
  return stepTicks(
    [
      Math.ceil(min / step - slack) * step,
      Math.floor(max / step + slack) * step,
    ],
    step,
  );
}

/**
 * A value axis as the file pins it: `fit` is the data's own round range, and
 * an end or a step the file sets wins. A pinned end may fall between round
 * steps; the ticks stay on round steps inside it. One end pinned past the
 * data's other end keeps the pin, with a step of room.
 */
export function pinnedAxis(
  fit: { domain: [number, number]; step: number },
  pin: AxisPin,
  clock = false,
): { domain: [number, number]; ticks: number[] } {
  let lo = pin.min ?? fit.domain[0];
  let hi = pin.max ?? fit.domain[1];
  if (!(hi > lo)) {
    if (pin.min != null) hi = lo + fit.step;
    else lo = hi - fit.step;
  }
  const ends = pin.min != null || pin.max != null;
  const round = ends ? (clock ? clockStep : niceStep)(hi - lo) : fit.step;
  const asked = pin.tick_interval;
  const step = asked && (hi - lo) / asked <= MAX_TICKS ? asked : round;
  return { domain: [lo, hi], ticks: inside(lo, hi, step) };
}
