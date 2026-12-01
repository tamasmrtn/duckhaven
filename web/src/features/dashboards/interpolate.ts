import type {
  ParameterSpec,
  ParameterType,
  RunParameter,
  RunWindow,
} from "@/types/dashboard";

/**
 * `$name` in a title, a description or a note, which shows that parameter's
 * value. `$$` is a dollar sign. The server's check reads text the same way.
 */
const TOKEN = /\$\$|\$([a-z][a-z0-9_]*)/g;
/** A value longer than this is cut, so a long list cannot push a title off the page. */
const MAX_TEXT = 80;
/** A list names this many values, then counts the rest. */
const NAMED = 3;
/** Shown while the run has yet to say what a parameter holds. */
export const PENDING = "…";

/** What text needs to know of one parameter in this run. */
export interface TextParameter {
  type: ParameterType;
  value: unknown;
  /** A required select is never empty; without a value it is still to come. */
  required?: boolean;
  /** A time range's window, as the run worked it out. */
  window?: RunWindow | null;
}

function cut(text: string): string {
  return text.length > MAX_TEXT ? `${text.slice(0, MAX_TEXT - 1)}…` : text;
}

/** A parameter's value as text: a choice by its label, a list, a range, a switch. */
export function parameterText(p: TextParameter, list?: RunParameter): string {
  const { type, value } = p;
  if (type === "time_range") return cut(p.window?.text ?? PENDING);
  if (type === "boolean") return value ? "On" : "Off";
  if (type === "range") {
    if (!Array.isArray(value) || value.length !== 2) return PENDING;
    // As the slider reads: inside what this view's data spans, when a bounds
    // query says so.
    const b =
      list?.bounds && list.bounds.min < list.bounds.max ? list.bounds : null;
    const [lo, hi] = value.map((n) =>
      b ? Math.min(Math.max(Number(n), b.min), b.max) : n,
    );
    return `${lo}–${hi}`;
  }
  const values = Array.isArray(value) ? value : value == null ? [] : [value];
  if (values.length === 0) return p.required ? PENDING : "All";
  const label = (v: unknown) => {
    const option = list?.options?.find((o) => String(o.value) === String(v));
    return option?.label ?? String(v);
  };
  const shown = values.slice(0, NAMED).map(label).join(", ");
  return cut(
    values.length > NAMED
      ? `${shown} and ${values.length - NAMED} more`
      : shown,
  );
}

/**
 * `text` with each `$name` it names replaced by `values[name]`, and `$$` by a
 * dollar sign. A name `values` does not hold shows as written.
 */
export function interpolate(
  text: string,
  values: Record<string, string>,
): string {
  return text.replace(TOKEN, (token, name: string | undefined) => {
    if (name === undefined) return "$";
    return Object.prototype.hasOwnProperty.call(values, name)
      ? values[name]
      : token;
  });
}

/** `text` filled from `texts`, or as written where there are none, as in the chat. */
export function filled(
  text: string,
  texts: Record<string, string> | undefined,
): string {
  return texts ? interpolate(text, texts) : text;
}

/**
 * `text` where no values are at hand, such as the list of dashboards: each
 * parameter it names shows as its label, or as its name when the labels are
 * not known either.
 */
export function withLabels(
  text: string,
  parameters?: Record<string, ParameterSpec>,
): string {
  return text.replace(TOKEN, (token, name: string | undefined) => {
    if (name === undefined) return "$";
    if (!parameters) return name;
    const p = parameters[name];
    return p ? (p.label ?? name) : token;
  });
}

/** The little of a Markdown tree that filling it in needs. */
interface MdNode {
  type: string;
  value?: string;
  children?: MdNode[];
}

/**
 * A remark plugin that fills parameter values into a note's text. Only text
 * changes: code shows as written, a link keeps where it goes, and a value is
 * inserted as text, so it is never read as Markdown or turned into a link.
 */
export function remarkParameters(values: Record<string, string>) {
  const fill = (node: MdNode) => {
    if (node.type === "text" && node.value !== undefined) {
      node.value = interpolate(node.value, values);
    }
    node.children?.forEach(fill);
  };
  return () => fill;
}
