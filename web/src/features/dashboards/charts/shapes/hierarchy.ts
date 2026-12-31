import type { Cell } from "@/types/dashboard";
import { colorScale, inkOn } from "../colorScale";
import { hierarchyOption, type Node } from "../options/distributions";
import { summed, type Mark } from "../../crossFilter";
import { colourOf, slotColour } from "../style";
import { itemTooltip } from "../tooltip";
import {
  named,
  number,
  percent,
  ruled,
  shade,
  short,
  showTooltip,
  written,
  type Context,
  type Drawing,
} from "./common";
import { ramp } from "./heatmap";

interface Part {
  /** The name as the rows give it, which colours are kept by. */
  key: string;
  path: string[];
  /** The same, as the rows give them. */
  keys: string[];
  value: number;
  /** What it stands for at each level down to it. */
  stands: Mark;
  /** The row of a leaf, which colour rules read. */
  row: Cell[] | null;
  children: Map<string, Part>;
}

/** Parts within parts, each as large as its value. */
export function hierarchy(ctx: Context): Drawing {
  const { chart, theme } = ctx;
  const kind = chart.type === "sunburst" ? "sunburst" : "treemap";
  const measure = chart.y[0];
  const levels = chart.levels ?? [];
  const root: Part = {
    key: "",
    path: [],
    keys: [],
    value: 0,
    stands: {},
    row: null,
    children: new Map(),
  };
  for (const row of ctx.rows) {
    const value = number(ctx.cell(row, measure.field)) ?? 0;
    if (value <= 0) continue;
    let part = root;
    root.value += value;
    for (const level of levels) {
      const cell = ctx.cell(row, level) ?? null;
      // What was summed into Other stops at the outermost level.
      if (cell === null && summed(part.path[0])) break;
      const key = cell === null ? "" : String(cell);
      let next = part.children.get(key);
      if (!next) {
        next = {
          key,
          path: [...part.path, named(key)],
          keys: [...part.keys, key],
          stands: summed(cell)
            ? part.stands
            : { ...part.stands, [level]: cell },
          value: 0,
          row: null,
          children: new Map(),
        };
        part.children.set(key, next);
      }
      next.value += value;
      part = next;
    }
    part.row = row;
  }
  const leaves: Part[] = [];
  const walk = (part: Part) => {
    if (part.children.size) part.children.forEach(walk);
    else if (part !== root) leaves.push(part);
  };
  walk(root);
  const scale = chart.color_scale
    ? colorScale(
        chart.color_scale,
        leaves.map((l) => l.value),
        ctx.dark,
      )
    : null;
  const top = (key: string) => {
    const own = chart.points?.[key]?.color;
    return own
      ? colourOf(own, ctx.dark)
      : slotColour(chart.colors[key] ?? null, chart.palette, ctx.dark);
  };
  const labels = chart.labels;
  const share = (part: Part) => percent(part.value / (root.value || 1));
  const label = (part: Part) => {
    const name = part.path[part.path.length - 1];
    const content = labels?.content ?? "value";
    if (content === "name") return name;
    return `${name}\n${content === "percent" ? share(part) : short(part.value, measure)}`;
  };
  // The part stepped into, as far as these rows still hold it.
  let from = root;
  for (const key of ctx.path) {
    const next = from.children.get(key);
    if (!next?.children.size) break;
    from = next;
  }
  // In the order ECharts numbers them: a part, then what is within it.
  const all: Part[] = [];
  const build = (part: Part, hue: string): Node => {
    all.push(part);
    const leaf = part.children.size === 0;
    const color =
      (part.row ? ruled(ctx, part.row) : null) ??
      (scale ? (leaf ? scale.at(part.value) : theme.borderStrong) : hue);
    return {
      name: part.path[part.path.length - 1],
      value: part.value,
      color: shade(ctx, color, part.stands),
      ink: inkOn(color),
      label: label(part),
      ...(leaf
        ? {}
        : {
            children: sorted(part).map((child) => build(child, hue)),
          }),
    };
  };
  const sorted = (part: Part) =>
    [...part.children.values()].sort((a, b) => b.value - a.value);
  const parts = sorted(from).map((part) =>
    build(part, top(from === root ? part.key : from.keys[0])),
  );
  const words = (part: Part) =>
    `${part.path.join(", ")}: ${written(part.value, measure)}, ${share(part)} of the whole`;
  const largest = sorted(from).slice(0, 8).map(words);
  const within = from === root ? "" : ` within ${from.path.join(", ")}`;
  const opens = (dataIndex: number) => {
    const part = all[dataIndex - 1];
    if (!part) return null;
    // The part itself where it holds parts, else the one holding it.
    const keys = part.children.size ? part.keys : part.keys.slice(0, -1);
    return keys.length > from.keys.length ? keys : null;
  };
  return {
    option: hierarchyOption({
      kind,
      name: measure.label,
      parts,
      depth: levels.length - from.path.length,
      theme,
      labels: labels?.show ?? true,
      tooltip: showTooltip(ctx)
        ? (p) => {
            // The first index is the unseen root.
            const part = all[p.dataIndex - 1] ?? from;
            return itemTooltip({
              hint: opens(p.dataIndex) ? undefined : ctx.hint?.(part.stands),
              title: part.path.join(" › ") || measure.label,
              lines: [
                { label: measure.label, value: written(part.value, measure) },
                { label: "Share", value: share(part) },
              ],
            });
          }
        : null,
    }),
    summary: `A ${kind} of ${measure.label}${within}, ${written(from.value, measure)} in all: ${largest.join("; ")}.`,
    crumbs: from.path,
    opens,
    // A part that holds others opens instead.
    pick: (i) => all[i - 1]?.stands ?? null,
    height: kind === "sunburst" ? 320 : 256,
    scale:
      scale && chart.color_scale!.show && leaves.length
        ? ramp(scale, measure)
        : undefined,
    items: all.flatMap((part, i) =>
      part.children.size ? [] : [{ text: words(part), series: 0, data: i + 1 }],
    ),
  };
}
