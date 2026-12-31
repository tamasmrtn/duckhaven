import { useState, type KeyboardEvent, type MouseEvent } from "react";
import type { Cell, DrillStep, RunWidget, WidgetSpec } from "@/types/dashboard";
import { formatPeriod } from "../chartData";
import {
  chosenOf,
  clickTargets,
  drilledSpec,
  pickable,
  type Mark,
  type Selection,
} from "../crossFilter";
import { MarkMenu } from "./MarkMenu";
import type { WidgetContext } from "./WidgetChrome";

/**
 * Where the last press or key on a widget was, to open its menu there. There is
 * one pointer on a page, so one place serves every widget.
 */
const last = { x: 0, y: 0 };

/**
 * What a widget does with a click on its marks: filter the dashboard by them,
 * drill into one, or ask which, in a menu.
 *
 * A click does what the file says (filter, unless `interactions.click` says
 * otherwise), and opens the menu where there is nothing to filter by but
 * something to drill into. A right-click, the menu key, and every click while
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

  const open = (mark: Mark) => setAsked({ mark, at: { ...last } });
  const valueOf = (mark: Mark) => (drill ? mark[drill.column] : undefined);
  const onAsk = (mark: Mark) => {
    if (valueOf(mark) !== undefined || pickable(targets, [mark]).length) {
      open(mark);
    }
  };
  const onPick = (marks: Mark[], add: boolean) => {
    const mark = marks.length === 1 ? marks[0] : null;
    if (mark && asking) return onAsk(mark);
    const value = mark ? valueOf(mark) : undefined;
    if (value !== undefined && click === "drill" && drill!.next && !add) {
      into(value);
    } else if (pickable(targets, marks).length) pick?.(targets, marks, add);
    else if (value !== undefined && click !== "none") open(mark!);
  };

  const selection: Selection | undefined =
    Object.keys(targets).length > 0 || drill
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
        }
      : undefined;

  let menu = null;
  if (asked && selection) {
    const { mark } = asked;
    const columns = pickable(targets, [mark]);
    const value = drill ? mark[drill.column] : undefined;
    const text = (column: string, cell: Cell | undefined) => {
      if (cell === null || cell === undefined || cell === "") return "(none)";
      return drill?.kind === "time" && column === drill.column
        ? formatPeriod(String(cell), drill.grain, true)
        : String(cell);
    };
    const named = [
      ...new Set([...(value !== undefined ? [drill!.column] : []), ...columns]),
    ];
    const only = columns.every(
      (c) =>
        selection.chosen[c].size === 1 &&
        selection.chosen[c].has(String(mark[c])),
    );
    menu = (
      <MarkMenu
        at={asked.at}
        title={named.map((c) => text(c, mark[c])).join(" · ")}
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
        copy={String(mark[named[0]] ?? "")}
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
    /** Where there is something to drill into, clicks can be made to ask. */
    ask: drill ? { on: asking, toggle: () => setAsking((on) => !on) } : null,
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
