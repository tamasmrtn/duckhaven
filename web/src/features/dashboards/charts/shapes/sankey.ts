import type { ChartMeasure } from "@/types/dashboard";
import { textWidth } from "../../widgets/textWidth";
import { sankeyOption, type Flow } from "../options/distributions";
import type { Mark } from "../../crossFilter";
import { colourOf, slotColour } from "../style";
import { itemTooltip } from "../tooltip";
import {
  named,
  number,
  percent,
  shade,
  showTooltip,
  text,
  written,
  type Context,
  type Drawing,
} from "./common";

/** The most onward flows a node's tooltip lists. */
const LISTED = 8;

/** How much flows from each thing to the next. */
export function sankey(ctx: Context): Drawing {
  const { chart, theme } = ctx;
  const measure: ChartMeasure = chart.y[0];
  const [from, to] = chart.levels ?? [];
  const names = new Map<string, string>();
  const id = (key: string, depth: number) => {
    // In stages, one name in two of them is two nodes.
    const made = chart.layered ? `${depth}:${key}` : key;
    names.set(made, key);
    return made;
  };
  const flows = new Map<string, Flow>();
  for (const row of ctx.rows) {
    const value = number(ctx.cell(row, measure.field)) ?? 0;
    if (value <= 0) continue;
    const depth = number(ctx.cell(row, "depth")) ?? 0;
    const source = id(text(ctx.cell(row, from)), depth);
    const target = id(text(ctx.cell(row, to)), depth + 1);
    const key = JSON.stringify([source, target]);
    const held = flows.get(key);
    if (held) held.value += value;
    else flows.set(key, { source, target, value });
  }
  const links = [...flows.values()];
  const out = new Map<string, number>();
  const into = new Map<string, number>();
  for (const l of links) {
    out.set(l.source, (out.get(l.source) ?? 0) + l.value);
    into.set(l.target, (into.get(l.target) ?? 0) + l.value);
  }
  const nodes = [...names].map(([made, key]) => {
    const own = chart.points?.[key]?.color;
    return {
      id: made,
      label: named(key),
      color: own
        ? colourOf(own, ctx.dark)
        : slotColour(chart.colors[key] ?? null, chart.palette, ctx.dark),
    };
  });
  const byId = new Map(nodes.map((n) => [n.id, n]));
  // The column a name stands in: the dimension of its stage where the query
  // names them, else the result's own source or target.
  const stands = (made: string, end: "source" | "target"): Mark => {
    const key = names.get(made)!;
    if (key === "(none)") return {};
    const depth = chart.layered ? Number(made.slice(0, made.indexOf(":"))) : 0;
    const stage = chart.layered ? depth : end === "source" ? 0 : 1;
    const column = ctx.levels?.[stage] ?? (end === "source" ? from : to);
    return { [column]: key };
  };
  // A node with nothing onward stands where its flows end.
  const nodeMarks = nodes.map((n) =>
    stands(n.id, out.has(n.id) ? "source" : "target"),
  );
  const linkMarks = links.map((l) => ({
    ...stands(l.source, "source"),
    ...stands(l.target, "target"),
  }));
  const label = (made: string) => byId.get(made)!.label;
  // Each node's flows onward, the largest first.
  const onward = (made: string) =>
    links
      .filter((l) => l.source === made)
      .sort((a, b) => b.value - a.value)
      .map((l) => ({ to: label(l.target), value: l.value }));
  const totals = (made: string) => [
    ...(into.has(made)
      ? [{ label: "In", value: written(into.get(made)!, measure) }]
      : []),
    ...(out.has(made)
      ? [{ label: "Out", value: written(out.get(made)!, measure) }]
      : []),
  ];
  // The arrow keys step through the nodes: ECharts can point at those alone.
  const words = nodes.map((n) => {
    const held = totals(n.id).map((t) => `${t.label.toLowerCase()} ${t.value}`);
    const to = onward(n.id)
      .slice(0, LISTED)
      .map((f) => `${f.to} ${written(f.value, measure)}`);
    return `${n.label}: ${held.join(", ")}${to.length ? `; to ${to.join(", ")}` : ""}`;
  });
  const flowWords = links.map(
    (l) =>
      `${label(l.source)} to ${label(l.target)}: ${written(l.value, measure)}`,
  );
  // Only the last nodes of a flow write past the plot.
  const margin = Math.min(
    140,
    Math.max(
      8,
      ...nodes
        .filter((n) => !out.has(n.id))
        .map((n) => textWidth(n.label) + 12),
    ),
  );
  return {
    option: sankeyOption({
      nodes: nodes.map((n, i) => ({
        ...n,
        color: shade(ctx, n.color, nodeMarks[i]),
      })),
      links,
      theme,
      vertical: chart.orientation === "vertical",
      align: chart.align ?? "justify",
      linkColor: chart.link_color ?? "gradient",
      margin,
      labels: chart.labels?.show ?? true,
      tooltip: showTooltip(ctx)
        ? (p) => {
            if (p.dataType === "edge") {
              const link = links[p.dataIndex];
              return itemTooltip({
                hint: ctx.hint?.(linkMarks[p.dataIndex]),
                title: `${label(link.source)} → ${label(link.target)}`,
                color: byId.get(link.source)!.color,
                lines: [
                  { label: measure.label, value: written(link.value, measure) },
                  {
                    label: `Of ${label(link.source)}`,
                    value: percent(link.value / out.get(link.source)!),
                  },
                ],
              });
            }
            const node = nodes[p.dataIndex];
            const to = onward(node.id);
            return itemTooltip({
              title: node.label,
              color: node.color,
              lines: [
                ...totals(node.id),
                ...to.slice(0, LISTED).map((f) => ({
                  label: `To ${f.to}`,
                  value: written(f.value, measure),
                })),
              ],
              hint:
                to.length > LISTED
                  ? `and ${to.length - LISTED} more`
                  : ctx.hint?.(nodeMarks[p.dataIndex]),
            });
          }
        : null,
    }),
    summary: `A flow diagram of ${measure.label}: ${flowWords.slice(0, 20).join("; ")}${
      flowWords.length > 20 ? `; and ${flowWords.length - 20} more` : ""
    }.`,
    height: 288,
    items: words.map((w, data) => ({ text: w, series: 0, data })),
    pick: (i, item) =>
      (item.dataType === "edge" ? linkMarks[i] : nodeMarks[i]) ?? null,
  };
}
