import { useState, type KeyboardEvent, type MouseEvent } from "react";
import type {
  Cell,
  DrillLink,
  DrillStep,
  RunWidget,
  WidgetSpec,
} from "@/types/dashboard";
import { formatPeriod } from "../chartData";
import {
  bare,
  chosenOf,
  clickTargets,
  drilledSpec,
  pickable,
  type Mark,
  type Selection,
} from "../crossFilter";
import { METRIC, recordsMark, waysFor } from "../through";
import { MarkMenu } from "./MarkMenu";
import type { WidgetContext } from "./WidgetChrome";

/**
 * Where the last press or key on a widget was, to open its menu there. There is
 * one pointer on a page, so one place serves every widget.
 */
const last = { x: 0, y: 0 };

/** The row behind a mark, where its values say which one it is. */
function rowOf(rows: RunWidget["rows"], mark: Mark): Mark {
  const at = (rows?.columns ?? []).map((c, i) => [c.name, i] as const);
  const asked = at.filter(([name]) => name in mark);
  if (asked.length === 0) return {};
  const found = rows!.data.filter((row) =>
    asked.every(([name, i]) => String(row[i]) === String(mark[name])),
  );
  return found.length === 1
    ? Object.fromEntries(at.map(([name, i]) => [name, found[0][i] ?? null]))
    : {};
}

/** The columns a widget's records and links take values from. */
function namedColumns(spec: WidgetSpec, links: DrillLink[]): Set<string> {
  const through = spec.drill_through;
  return new Set([
    ...(spec.query?.dimensions ?? []).map(bare),
    ...(spec.query?.grain ? [spec.query.grain] : []),
    ...Object.values(through?.params ?? {}),
    ...links.flatMap((link) => [
      ...[...(link.url ?? "").matchAll(/\{([^{}]+)\}/g)].map((m) => m[1]),
      ...Object.values(link.params ?? {}),
    ]),
  ]);
}

/**
 * What a widget does with a click on its marks: filter the dashboard by them,
 * drill into one, or ask which, in a menu that also leads to what is behind.
 *
 * A click does what the file says (filter, unless `interactions.click` says
 * otherwise), and opens the menu where there is nothing to filter by but
 * something else to do. A right-click, the menu key, and every click while
 * `asking` is on, open the menu.
 */
export function useMarkActions(
  spec: WidgetSpec,
  event: RunWidget | undefined,
  stale: boolean,
  context: WidgetContext,
) {
  const [asking, setAsking] = useState(false);
  const [asked, setAsked] = useState<{
    mark: Mark;
    row?: Mark;
    at: { x: number; y: number };
  } | null>(null);
  const { pick, drill: drills } = context;
  /** The widget as its drill left it. */
  const shown = drilledSpec(spec, event?.drill);
  const targets = pick
    ? clickTargets(shown, context.parameters, context.filters ?? [])
    : {};
  // The marks of an answer on its way out are of a level already left.
  const drill =
    drills &&
    !stale &&
    event?.drill &&
    (event.drill.next || event.drill.by.length > 0)
      ? event.drill
      : undefined;
  const click = spec.interactions?.click ?? "filter";
  const steps = drills?.steps[spec.id] ?? [];
  const into = (value: DrillStep["value"], by?: string) =>
    drills?.set(spec.id, [...steps, { value, ...(by && { by }) }]);

  // Records and links, of the answer on screen only.
  const links = context.follow ? (spec.drill_through?.links ?? []) : [];
  const behind =
    !stale && event && (links.length || (context.records && event.records))
      ? event
      : undefined;
  const beyond = (mark: Mark, row?: Mark) => {
    const known = { ...(row ?? rowOf(behind?.rows, mark)), ...mark };
    return {
      records:
        behind && context.records
          ? recordsMark(shown, behind, mark, known)
          : null,
      ways: behind
        ? waysFor(links, known, context.parameters, shown.query?.grain)
        : [],
    };
  };
  const takes = (mark: Mark, row?: Mark) => {
    const found = beyond(mark, row);
    return !!found.records || found.ways.length > 0;
  };

  const open = (mark: Mark, row?: Mark) =>
    setAsked({ mark, row, at: { ...last } });
  const valueOf = (mark: Mark) => (drill ? mark[drill.column] : undefined);
  const hasMore = (mark: Mark, row?: Mark) =>
    valueOf(mark) !== undefined || takes(mark, row);
  const onAsk = (mark: Mark, row?: Mark) => {
    if (pickable(targets, [mark]).length || hasMore(mark, row)) {
      open(mark, row);
    }
  };
  const onPick = (marks: Mark[], add: boolean, row?: Mark) => {
    const mark = marks.length === 1 ? marks[0] : null;
    if (mark && asking) return onAsk(mark, row);
    const value = mark ? valueOf(mark) : undefined;
    if (value !== undefined && click === "drill" && drill!.next && !add) {
      into(value);
    } else if (pickable(targets, marks).length) pick?.(targets, marks, add);
    else if (mark && click !== "none" && hasMore(mark, row)) open(mark, row);
  };

  const selection: Selection | undefined =
    Object.keys(targets).length > 0 || drill || behind
      ? {
          targets,
          chosen: chosenOf(targets),
          onPick,
          onAsk,
          drill: drill && {
            column: drill.column,
            label: drill.next?.label ?? null,
            click,
          },
          through: behind && {
            takes,
            columns: namedColumns(shown, links),
          },
        }
      : undefined;

  let menu = null;
  if (asked && selection) {
    const { mark, row } = asked;
    const columns = pickable(targets, [mark]);
    const value = drill ? mark[drill.column] : undefined;
    const { records, ways } = beyond(mark, row);
    const text = (column: string, cell: Cell | undefined) => {
      if (cell === null || cell === undefined || cell === "") return "(none)";
      return drill?.kind === "time" && column === drill.column
        ? formatPeriod(String(cell), drill.grain, true)
        : String(cell);
    };
    const named = [
      ...new Set([
        ...(value !== undefined ? [drill!.column] : []),
        ...columns,
        ...Object.keys(records?.values ?? {}),
      ]),
    ];
    // A mark that only leads elsewhere is named by what was clicked.
    const titled = named.length
      ? named
      : Object.keys(mark).filter((c) => c !== METRIC);
    const title = titled.map((c) => text(c, mark[c] ?? row?.[c])).join(" · ");
    const only = columns.every(
      (c) =>
        selection.chosen[c].size === 1 &&
        selection.chosen[c].has(String(mark[c])),
    );
    menu = (
      <MarkMenu
        at={asked.at}
        title={title}
        filter={
          columns.length
            ? {
                label: `${only ? "Stop filtering" : "Filter"} by ${columns
                  .map((c) => targets[c].label)
                  .join(" and ")}`,
                run: () => pick?.(targets, [mark], false),
              }
            : undefined
        }
        down={value !== undefined ? drill!.next : null}
        by={value !== undefined ? drill!.by : []}
        onDrill={(by) => into(value as DrillStep["value"], by)}
        records={
          records
            ? () =>
                context.records?.(spec.id, {
                  mark: records,
                  summary: Object.entries(records.values)
                    .map(([c, v]) => text(c, v))
                    .join(" · "),
                })
            : undefined
        }
        ways={ways}
        onFollow={(way) => context.follow?.(way)}
        copy={String(mark[titled[0]] ?? row?.[titled[0]] ?? "")}
        onClose={() => setAsked(null)}
      />
    );
  }

  const press = (e: MouseEvent) => {
    Object.assign(last, { x: e.clientX, y: e.clientY });
  };
  return {
    shown,
    selection,
    menu,
    /**
     * Where a click does one thing and the menu offers others, clicks can be
     * made to ask, for who cannot right-click.
     */
    ask:
      drill || (behind && Object.keys(targets).length > 0)
        ? { on: asking, toggle: () => setAsking((on) => !on) }
        : null,
    /** The steps taken, and keeping only the first of them. */
    trail: steps.length
      ? { back: (n: number) => drills!.set(spec.id, steps.slice(0, n)) }
      : null,
    /** For the card around the marks, to know where the menu belongs. */
    track: {
      onPointerDownCapture: press,
      onContextMenuCapture: press,
      onKeyDownCapture: (e: KeyboardEvent) => {
        const box = (e.target as Element).getBoundingClientRect();
        Object.assign(last, {
          x: box.x + box.width / 2,
          y: box.y + box.height / 2,
        });
      },
    },
  };
}
