/**
 * A chart's tooltip, built as DOM nodes. Every cell value in it is untrusted
 * text, and ECharts renders a string tooltip as HTML, so nothing here goes in
 * as markup: only `textContent` and style properties.
 */
import type { ChartSeries, Datum, Mark } from "../chartData";
import { formatValue } from "../format";

function element(tag: string, className?: string, text?: string): HTMLElement {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

/** A line's key: a short stroke in its colour, dotted for a dotted line. */
function swatch(color: string, dash: "solid" | "dotted"): HTMLElement {
  const node = element("span", "w-3 shrink-0");
  node.setAttribute("aria-hidden", "true");
  node.style.borderTop = `2px ${dash} ${color}`;
  return node;
}

const CARD =
  "rounded-md border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-2.5 py-2 text-xs shadow-[var(--shadow-e2)]";

/** A tooltip over one mark: what it is, then each thing it measures. */
export function itemTooltip({
  title,
  color,
  lines,
  hint,
}: {
  title: string;
  color?: string;
  lines: { label?: string; value: string }[];
  hint?: string;
}): HTMLElement {
  const root = element("div", CARD);
  const head = element("p", "mb-1 flex items-center gap-2 text-text-secondary");
  if (color) {
    const key = element("span", "size-2 shrink-0 rounded-[2px]");
    key.setAttribute("aria-hidden", "true");
    key.style.backgroundColor = color;
    head.append(key);
  }
  head.append(title);
  root.append(head);
  for (const line of lines) {
    const row = element("p", "text-text-secondary");
    if (line.label) row.append(`${line.label} `);
    row.append(
      element("span", "font-medium tabular-nums text-text-primary", line.value),
    );
    root.append(row);
  }
  if (hint) {
    root.append(element("p", "mt-1.5 text-2xs text-text-tertiary", hint));
  }
  return root;
}

export function seriesTooltip({
  datum,
  series,
  colors,
  title,
  hint,
  marks,
  stacked,
  share,
  extra: columns,
}: {
  datum: Datum;
  series: ChartSeries[];
  colors: string[];
  title: string;
  /** What a click on this point does. */
  hint?: string;
  marks?: Map<string, Map<string, Mark[]>>;
  /** List the series as their lines stack at this x, highest first. */
  stacked?: boolean;
  /** Each series' share of this x, for a chart drawn in shares. */
  share?: (series: ChartSeries) => string | null;
  /** More columns of the row behind a series, as the file asks. */
  extra?: (series: ChartSeries) => { name: string; value: string }[];
}): HTMLElement {
  const at = (s: ChartSeries) => {
    const v = datum[s.key];
    return typeof v === "number" && Number.isFinite(v) ? v : null;
  };
  const rows = series.map((s, i) => ({ s, color: colors[i] }));
  if (stacked) {
    rows.sort((a, b) => {
      const x = at(a.s);
      const y = at(b.s);
      return x === null ? (y === null ? 0 : 1) : y === null ? -1 : y - x;
    });
  }

  const root = element("div", CARD);
  root.append(element("p", "mb-1 text-text-secondary", title));
  // Every series at this x, so the pointer never has to find a line.
  const list = element("ul", "space-y-0.5");
  for (const { s, color } of rows) {
    const item = element("li", "flex items-center gap-2");
    item.append(
      swatch(color, s.dash),
      element(
        "span",
        "font-medium tabular-nums text-text-primary",
        formatValue(datum[s.key] ?? null, s.measure),
      ),
    );
    const part = share?.(s);
    if (part) item.append(element("span", "text-text-tertiary", part));
    if (series.length > 1) {
      item.append(element("span", "text-text-secondary", s.label));
    }
    list.append(item);
    for (const column of columns?.(s) ?? []) {
      const line = element("li", "pl-5 text-text-secondary", `${column.name} `);
      line.append(
        element("span", "tabular-nums text-text-primary", column.value),
      );
      list.append(line);
    }
  }
  root.append(list);

  const marked = series.flatMap((s) =>
    (marks?.get(s.key)?.get(datum.x) ?? []).map((mark) => ({ s, mark })),
  );
  if (marked.length > 0) {
    const points = element(
      "ul",
      "mt-1.5 space-y-0.5 border-t border-[var(--border-subtle)] pt-1.5",
    );
    for (const { s, mark } of marked) {
      const item = element("li", "text-text-secondary");
      item.append(
        element("span", "font-medium text-text-primary", mark.label),
        series.length > 1 ? ` · ${s.label}` : "",
      );
      for (const d of mark.details) {
        item.append(
          ` · ${d.name} `,
          element(
            "span",
            "tabular-nums text-text-primary",
            formatValue(d.value, d.format),
          ),
        );
      }
      points.append(item);
    }
    root.append(points);
  }
  if (hint) {
    root.append(element("p", "mt-1.5 text-2xs text-text-tertiary", hint));
  }
  return root;
}
