import { useId, useRef, useState } from "react";
import { Check, ChevronsUpDown, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Command,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
} from "@/components/ui/command";
import { Input } from "@/components/ui/input";
import { PageToolbar } from "@/components/ui/page-header";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Slider } from "@/components/ui/slider";
import { useSemanticModel } from "@/queries/semantic";
import type {
  BooleanParameterSpec,
  DimensionParameterSpec,
  ParameterSpec,
  RangeParameterSpec,
  RunOption,
  RunParameter,
  TimeRangeParameterSpec,
} from "@/types/dashboard";
import { cn } from "@/utils";
import { bare } from "./crossFilter";
import {
  DATES,
  hasParameters,
  MAX_VALUES,
  runFilters,
  sameChoice,
  searchKey,
  TIME_PRESETS,
  withCrossFilter,
  withoutParameters,
  withParameter,
  type DashboardSearch,
  type ParameterValue,
} from "./params";

/** The select value standing for a window the file spells out. */
const DEFAULT = "__default__";
/** The select value standing for "no filter". */
const ALL = "__all__";
/** The select value that asks for two dates to pick a window by. */
const CUSTOM = "__custom__";

type Value = ParameterValue;
type Scalar = Exclude<Value, null | unknown[]>;

const PRESET_LABELS = new Map(TIME_PRESETS);

function TimeRangeFilter({
  name,
  param,
  value,
  onChange,
}: {
  name: string;
  param: TimeRangeParameterSpec;
  value: Value | undefined;
  onChange: (value: Value | undefined) => void;
}) {
  const preset =
    typeof param.default === "string" && PRESET_LABELS.has(param.default)
      ? param.default
      : null;
  // A window spelled out in the file is not one of the presets, so it gets an
  // entry of its own.
  const spelled = param.default != null && preset === null;
  const fallback = preset ?? (spelled ? DEFAULT : ALL);
  const current =
    value === undefined ? fallback : value === null ? ALL : String(value);
  const label = param.label ?? name;
  const dates = DATES.exec(current);
  const [custom, setCustom] = useState(false);
  const select = (
    <Select
      value={current}
      onValueChange={(v) => {
        if (v === CUSTOM) return setCustom(true);
        setCustom(false);
        // Choosing what the file sets leaves the URL.
        onChange(v === fallback ? undefined : v === ALL ? null : v);
      }}
    >
      <SelectTrigger aria-label={label} className="h-7 w-auto gap-1.5 text-xs">
        <span className="text-text-tertiary">{label}:</span>
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={ALL} className="text-xs">
          All time
        </SelectItem>
        {spelled && (
          <SelectItem value={DEFAULT} className="text-xs">
            As the dashboard sets it
          </SelectItem>
        )}
        {TIME_PRESETS.map(([key, text]) => (
          <SelectItem key={key} value={key} className="text-xs">
            {text}
          </SelectItem>
        ))}
        {current !== DEFAULT &&
          current !== ALL &&
          !PRESET_LABELS.has(current) && (
            <SelectItem value={current} className="text-xs">
              {dates ? `${dates[1]} to ${dates[2]}` : current}
            </SelectItem>
          )}
        <SelectItem value={CUSTOM} className="text-xs">
          Custom range…
        </SelectItem>
      </SelectContent>
    </Select>
  );
  if (!custom && !dates) return select;
  return (
    <div className="flex flex-wrap items-center gap-1">
      {select}
      <DateRange
        // Dates set from elsewhere, such as a brush, start the inputs over.
        key={current}
        label={label}
        from={dates?.[1] ?? ""}
        to={dates?.[2] ?? ""}
        onChange={onChange}
      />
    </div>
  );
}

/** A window picked by its first and last day, applied once both make one. */
function DateRange({
  label,
  from,
  to,
  onChange,
}: {
  label: string;
  from: string;
  to: string;
  onChange: (value: string) => void;
}) {
  const [first, setFirst] = useState(from);
  const [last, setLast] = useState(to);
  const backwards = !!first && !!last && first > last;
  const commit = () => {
    const next = `${first}..${last}`;
    if (!backwards && DATES.test(next) && next !== `${from}..${to}`) {
      onChange(next);
    }
  };
  const input = (end: string, value: string, set: (v: string) => void) => (
    <Input
      type="date"
      aria-label={`${label} ${end}`}
      aria-invalid={backwards || undefined}
      value={value}
      onChange={(e) => set(e.target.value)}
      onBlur={commit}
      onKeyDown={(e) => e.key === "Enter" && commit()}
      className="h-7 w-auto text-xs"
    />
  );
  return (
    <>
      {input("from", first, setFirst)}
      <span className="text-2xs text-text-tertiary">to</span>
      {input("to", last, setLast)}
      {backwards && (
        <span role="alert" className="text-2xs text-[var(--status-failed)]">
          The first day is after the last.
        </span>
      )}
    </>
  );
}

function DimensionFilter({
  ws,
  name,
  param,
  list,
  value,
  onChange,
}: {
  ws: string;
  name: string;
  param: DimensionParameterSpec;
  list: RunParameter | undefined;
  value: Value | undefined;
  onChange: (value: Value | undefined) => void;
}) {
  const { data: model } = useSemanticModel(ws, param.model);
  const dimension = model?.dimensions.find((d) => d.name === param.dimension);
  return (
    <ListFilter
      label={param.label ?? dimension?.display_name ?? name}
      list={list}
      multiple={param.multiple ?? false}
      required={false}
      value={value}
      fallback={param.default ?? null}
      onChange={onChange}
    />
  );
}

/**
 * A filter whose choices the run lists, as the viewer: a dimension's values or
 * a select's options. Until they come it says so; where the viewer may not
 * read them, or they could not be read, a value is typed instead.
 */
function ListFilter({
  label,
  list,
  multiple,
  required,
  value,
  fallback,
  onChange,
}: {
  label: string;
  list: RunParameter | undefined;
  multiple: boolean;
  /** Never empty: with nothing chosen, it shows the first option, which the run took. */
  required: boolean;
  value: Value | undefined;
  fallback: Value;
  onChange: (value: Value | undefined) => void;
}) {
  const unset = value === undefined || (required && value === null);
  const effective = unset ? (fallback ?? list?.value ?? null) : value;
  // Choosing what the file sets leaves the URL; anything else is written there.
  const choose = (next: Value) =>
    onChange(sameChoice(next, fallback) ? undefined : next);
  const typed = list !== undefined && list.state !== "ok";
  const options = list?.options ?? undefined;
  const truncated = list?.truncated ?? false;

  if (multiple) {
    const held: Scalar[] = Array.isArray(effective)
      ? effective
      : effective == null
        ? []
        : [effective];
    const chooseAll = (next: Scalar[]) =>
      choose(next.length === 0 ? null : next);
    return typed ? (
      <ChipInput label={label} values={held} onChange={chooseAll} />
    ) : (
      <MultiSelect
        label={label}
        options={options}
        truncated={truncated}
        values={held}
        onChange={chooseAll}
      />
    );
  }
  const one = Array.isArray(effective) ? null : effective;
  return typed ? (
    <TextFilter label={label} value={one} onChange={choose} />
  ) : (
    <SingleSelect
      label={label}
      options={options}
      truncated={truncated}
      value={one}
      all={!required}
      onChange={choose}
    />
  );
}

/** One value typed in, where there is no list to pick from. */
function TextFilter({
  label,
  value,
  onChange,
}: {
  label: string;
  value: Scalar | null;
  onChange: (next: Value) => void;
}) {
  const [draft, setDraft] = useState<string | null>(null);
  const commit = () => {
    if (draft === null) return;
    onChange(draft.trim() === "" ? null : draft.trim());
    setDraft(null);
  };
  return (
    <label className="flex items-center gap-1.5 text-xs">
      <span className="text-text-tertiary">{label}:</span>
      <Input
        value={draft ?? (value == null ? "" : String(value))}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={commit}
        onKeyDown={(e) => e.key === "Enter" && commit()}
        placeholder="All"
        aria-label={label}
        className="h-7 w-32 text-xs"
      />
    </label>
  );
}

/** What a list shows for an option: its label, or its value. */
const optionText = (o: RunOption) => o.label ?? String(o.value);

/** Says a list holds only its first 1,000 choices. */
function Truncated() {
  return (
    <p className="border-t px-2 py-1.5 text-2xs text-text-tertiary">
      The first 1,000 values; search finds only these.
    </p>
  );
}

/** A value the address holds that the list does not offer: applied as given. */
function NotOffered() {
  return (
    <span className="ml-auto pl-2 text-text-tertiary">{" not offered"}</span>
  );
}

/** One value from a list, searchable. Choosing one applies it at once. */
function SingleSelect({
  label,
  options,
  truncated,
  value,
  all,
  onChange,
}: {
  label: string;
  /** Undefined until the run lists them. */
  options: RunOption[] | undefined;
  truncated: boolean;
  value: Scalar | null;
  /** Offer "All", for no filter. */
  all: boolean;
  onChange: (next: Value) => void;
}) {
  const [open, setOpen] = useState(false);
  const current = value === null ? null : String(value);
  const chosen = options?.find((o) => String(o.value) === current);
  const pick = (next: Value) => {
    setOpen(false);
    onChange(next);
  };
  const shown =
    current === null
      ? all
        ? "All"
        : options === undefined
          ? "Loading…"
          : "None"
      : chosen
        ? optionText(chosen)
        : current;
  const mark = (on: boolean) => (
    <Check
      className={cn("size-3.5", on ? "opacity-100" : "opacity-0")}
      aria-hidden
    />
  );
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button
          variant="outline"
          role="combobox"
          aria-expanded={open}
          aria-label={label}
          className="h-7 max-w-80 gap-1.5 px-3 text-xs font-normal"
        >
          <span className="text-text-tertiary">{label}:</span>
          <span className="truncate">{shown}</span>
          <ChevronsUpDown
            className="size-3.5 shrink-0 opacity-50"
            aria-hidden
          />
        </Button>
      </PopoverTrigger>
      <PopoverContent className="w-60 p-0" align="start">
        <Command>
          <CommandInput placeholder="Search…" className="h-8 text-xs" />
          <CommandList>
            <CommandEmpty className="py-3 text-center text-xs">
              {options === undefined ? "Loading…" : "No match."}
            </CommandEmpty>
            <CommandGroup>
              {all && (
                <CommandItem
                  value="__all__"
                  keywords={["all"]}
                  onSelect={() => pick(null)}
                  aria-checked={current === null}
                  className="text-xs"
                >
                  {mark(current === null)}
                  All
                </CommandItem>
              )}
              {current !== null && !chosen && (
                <CommandItem
                  value={current}
                  onSelect={() => pick(value)}
                  aria-checked
                  className="text-xs"
                >
                  {mark(true)}
                  {current}
                  <NotOffered />
                </CommandItem>
              )}
              {(options ?? []).map((o) => (
                <CommandItem
                  key={String(o.value)}
                  value={String(o.value)}
                  keywords={o.label ? [o.label] : undefined}
                  onSelect={() => pick(o.value)}
                  aria-checked={String(o.value) === current}
                  className="text-xs"
                >
                  {mark(String(o.value) === current)}
                  {optionText(o)}
                </CommandItem>
              ))}
            </CommandGroup>
          </CommandList>
          {truncated && <Truncated />}
        </Command>
      </PopoverContent>
    </Popover>
  );
}

/** "All", the one or two values chosen, or how many. */
function summary(values: string[]): string {
  if (values.length === 0) return "All";
  return values.length <= 2 ? values.join(", ") : `${values.length} selected`;
}

/**
 * Several values from a list, searchable. Ticking them changes nothing until
 * the list closes, so choosing five regions runs the dashboard once.
 */
function MultiSelect({
  label,
  options,
  truncated,
  values,
  onChange,
}: {
  label: string;
  /** Undefined until the run lists them. */
  options: RunOption[] | undefined;
  truncated: boolean;
  values: Scalar[];
  onChange: (next: Scalar[]) => void;
}) {
  const held = values.map(String);
  const [draft, setDraft] = useState<string[] | null>(null);
  const current = draft ?? held;
  const offered = new Map((options ?? []).map((o) => [String(o.value), o]));
  // A value the address holds that the list lacks still shows, to take it out.
  const missing = held.filter((v) => !offered.has(v));
  const original = new Map<string, Scalar>([
    ...(options ?? []).map((o): [string, Scalar] => [String(o.value), o.value]),
    ...values.map((v): [string, Scalar] => [String(v), v]),
  ]);
  const text = (v: string) => {
    const o = offered.get(v);
    return o ? optionText(o) : v;
  };
  const toggle = (v: string) =>
    setDraft((d) => {
      const now = d ?? held;
      return now.includes(v) ? now.filter((x) => x !== v) : [...now, v];
    });
  const openChange = (open: boolean) => {
    if (open) {
      setDraft(held);
      return;
    }
    if (draft !== null && !sameChoice(draft, held)) {
      onChange(draft.map((v) => original.get(v) ?? v));
    }
    setDraft(null);
  };
  const item = (
    v: string,
    shown: string,
    lacking: boolean,
    keywords?: string[],
  ) => (
    <CommandItem
      key={v}
      value={v}
      keywords={keywords}
      onSelect={() => toggle(v)}
      aria-checked={current.includes(v)}
      className="text-xs"
    >
      <Check
        className={cn(
          "size-3.5",
          current.includes(v) ? "opacity-100" : "opacity-0",
        )}
        aria-hidden
      />
      {shown}
      {lacking && <NotOffered />}
    </CommandItem>
  );
  return (
    <Popover open={draft !== null} onOpenChange={openChange}>
      <PopoverTrigger asChild>
        <Button
          variant="outline"
          role="combobox"
          aria-expanded={draft !== null}
          aria-label={label}
          className="h-7 max-w-80 gap-1.5 px-3 text-xs font-normal"
        >
          <span className="text-text-tertiary">{label}:</span>
          <span className="truncate">{summary(current.map(text))}</span>
          <ChevronsUpDown
            className="size-3.5 shrink-0 opacity-50"
            aria-hidden
          />
        </Button>
      </PopoverTrigger>
      <PopoverContent className="w-60 p-0" align="start">
        <Command>
          <CommandInput placeholder="Search…" className="h-8 text-xs" />
          <CommandList>
            <CommandEmpty className="py-3 text-center text-xs">
              {options === undefined ? "Loading…" : "No match."}
            </CommandEmpty>
            <CommandGroup>
              <CommandItem
                value="__all__"
                keywords={["all"]}
                onSelect={() => setDraft([])}
                className="text-xs"
              >
                <Check
                  className={cn(
                    "size-3.5",
                    current.length === 0 ? "opacity-100" : "opacity-0",
                  )}
                  aria-hidden
                />
                All
              </CommandItem>
              {missing.map((v) => item(v, v, true))}
              {(options ?? []).map((o) =>
                item(
                  String(o.value),
                  optionText(o),
                  false,
                  o.label ? [o.label] : undefined,
                ),
              )}
            </CommandGroup>
          </CommandList>
          {truncated && <Truncated />}
        </Command>
      </PopoverContent>
    </Popover>
  );
}

/**
 * Several values typed one at a time, where there is no list to pick from:
 * Enter adds one, and Backspace in an empty box takes the last out.
 */
function ChipInput({
  label,
  values,
  onChange,
}: {
  label: string;
  values: Scalar[];
  onChange: (next: Scalar[]) => void;
}) {
  const [draft, setDraft] = useState("");
  const add = () => {
    const v = draft.trim();
    setDraft("");
    if (v === "" || values.map(String).includes(v)) return;
    if (values.length < MAX_VALUES) onChange([...values, v]);
  };
  return (
    <div
      className="flex items-center gap-1.5 text-xs"
      role="group"
      aria-label={label}
    >
      <span className="text-text-tertiary">{label}:</span>
      {values.map((v) => (
        <span
          key={String(v)}
          className="inline-flex h-6 items-center gap-1 rounded-sm border border-input px-1.5"
        >
          {String(v)}
          <button
            type="button"
            aria-label={`Remove ${String(v)}`}
            onClick={() => onChange(values.filter((x) => x !== v))}
            className="text-text-tertiary hover:text-text-primary"
          >
            <X className="size-3" aria-hidden />
          </button>
        </span>
      ))}
      <Input
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={add}
        onKeyDown={(e) => {
          if (e.key === "Enter") add();
          else if (e.key === "Backspace" && draft === "" && values.length > 0) {
            onChange(values.slice(0, -1));
          }
        }}
        placeholder={values.length === 0 ? "All" : "Add…"}
        aria-label={`Add a value to ${label}`}
        className="h-7 w-28 text-xs"
      />
    </div>
  );
}

/**
 * Two ends between the file's min and max, both inclusive. The dashboard runs
 * when a thumb is let go, not while it moves.
 */
function RangeFilter({
  name,
  param,
  list,
  value,
  onChange,
}: {
  name: string;
  param: RangeParameterSpec;
  list: RunParameter | undefined;
  value: Value | undefined;
  onChange: (value: Value | undefined) => void;
}) {
  const label = param.label ?? name;
  // A bounds query narrows the slider to what this view's data spans.
  const bounds =
    list?.bounds && list.bounds.min < list.bounds.max ? list.bounds : null;
  const lo = bounds?.min ?? param.min;
  const hi = bounds?.max ?? param.max;
  const step = param.step ?? 1;
  const whole: [number, number] = [param.min, param.max];
  const fallback = param.default ?? whole;
  const given =
    Array.isArray(value) &&
    value.length === 2 &&
    value.every((v) => typeof v === "number")
      ? (value as number[])
      : value === null
        ? whole
        : fallback;
  // The server keeps an end inside min and max; the slider keeps it inside
  // what the data spans too.
  const clamp = (n: number) => Math.min(Math.max(n, lo), hi);
  const current = [clamp(given[0]), clamp(given[1])];
  // Where the thumbs are while a pointer drags them. A key commits each step
  // at once, so it needs none, and Radix reports a key's commit before its
  // change, which would leave a stale position behind.
  const [moving, setMoving] = useState<number[]>();
  const keyed = useRef(false);
  const [open, setOpen] = useState(false);
  const shown = moving ?? current;
  const commit = (next: number[]) => {
    const same =
      (next[0] === fallback[0] && next[1] === fallback[1]) ||
      // All that the data spans is the whole range, which a file with
      // no default sets.
      (param.default == null && next[0] === lo && next[1] === hi);
    onChange(same ? undefined : next);
  };
  const here = bounds ? `${label} runs from ${lo} to ${hi} here.` : undefined;
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button
          variant="outline"
          aria-label={label}
          className="h-7 gap-1.5 px-3 text-xs font-normal"
        >
          <span className="text-text-tertiary">{label}:</span>
          <span className="tabular-nums" title={here}>
            {shown[0]}–{shown[1]}
          </span>
          <ChevronsUpDown
            className="size-3.5 shrink-0 opacity-50"
            aria-hidden
          />
        </Button>
      </PopoverTrigger>
      <PopoverContent className="w-72 space-y-3 p-3" align="start">
        <div className="flex items-end gap-2">
          <RangeEnd
            label={`${label}, from`}
            caption="From"
            value={shown[0]}
            onCommit={(n) => commit([Math.min(clamp(n), shown[1]), shown[1]])}
          />
          <span className="pb-1.5 text-xs text-text-tertiary">–</span>
          <RangeEnd
            label={`${label}, to`}
            caption="To"
            value={shown[1]}
            onCommit={(n) => commit([shown[0], Math.max(clamp(n), shown[0])])}
          />
        </div>
        <Slider
          className="w-full"
          min={lo}
          max={hi}
          step={step}
          value={shown}
          onKeyDown={() => (keyed.current = true)}
          onPointerDown={() => (keyed.current = false)}
          onValueChange={(v) => {
            if (!keyed.current) setMoving(v);
          }}
          onValueCommit={(v) => {
            setMoving(undefined);
            commit([v[0], v[1]]);
          }}
          thumbLabels={[`${label}, from`, `${label}, to`]}
        />
        <div className="flex justify-between text-2xs tabular-nums text-text-tertiary">
          <span>{lo}</span>
          <span>{hi}</span>
        </div>
        {here && <p className="text-2xs text-text-tertiary">{here}</p>}
      </PopoverContent>
    </Popover>
  );
}

/**
 * One end of a range, typed: a value that is not a number goes back to what
 * the range holds, and Enter or leaving the field applies it.
 */
function RangeEnd({
  label,
  caption,
  value,
  onCommit,
}: {
  label: string;
  caption: string;
  value: number;
  onCommit: (value: number) => void;
}) {
  const [text, setText] = useState<string>();
  const apply = () => {
    const n = text === undefined || text.trim() === "" ? NaN : Number(text);
    setText(undefined);
    if (Number.isFinite(n) && n !== value) onCommit(n);
  };
  return (
    <label className="flex flex-1 flex-col gap-1 text-2xs text-text-tertiary">
      {caption}
      <Input
        type="number"
        inputMode="decimal"
        aria-label={label}
        className="h-7 text-xs tabular-nums"
        value={text ?? String(value)}
        onChange={(e) => setText(e.target.value)}
        onBlur={apply}
        onKeyDown={(e) => {
          if (e.key === "Enter") apply();
          if (e.key === "Escape") setText(undefined);
        }}
      />
    </label>
  );
}

/** A switch, on or off. */
function BooleanFilter({
  name,
  param,
  value,
  onChange,
}: {
  name: string;
  param: BooleanParameterSpec;
  value: Value | undefined;
  onChange: (value: Value | undefined) => void;
}) {
  const id = useId();
  const fallback = param.default ?? false;
  const checked =
    typeof value === "boolean" ? value : value === null ? false : fallback;
  // Boxed like the filters beside it, and the whole box takes the click.
  return (
    <label
      htmlFor={id}
      className="flex h-7 cursor-pointer items-center gap-1.5 rounded-md border border-input bg-background px-3 text-xs text-text-secondary hover:bg-accent"
    >
      <Checkbox
        id={id}
        checked={checked}
        onCheckedChange={(c) => {
          const next = c === true;
          onChange(next === fallback ? undefined : next);
        }}
      />
      {param.label ?? name}
    </label>
  );
}

/**
 * The dashboard's parameters, in one row above every widget they scope. Each
 * choice is kept in the URL, so a filtered view can be bookmarked and shared.
 */
export function DashboardFilters({
  ws,
  parameters,
  lists,
  search,
  onChange,
}: {
  ws: string;
  parameters: Record<string, ParameterSpec>;
  /** What the run listed for each filter, by parameter. */
  lists?: Record<string, RunParameter>;
  search: DashboardSearch;
  onChange: (next: DashboardSearch) => void;
}) {
  const entries = Object.entries(parameters);
  const crossed = runFilters(search);
  if (entries.length === 0 && crossed.length === 0) return null;
  const set = (name: string, value: Value | undefined) =>
    onChange(withParameter(search, name, value));
  return (
    <PageToolbar>
      {entries.map(([name, param]) => {
        const value = search[searchKey(name)];
        const list = lists?.[name];
        const onChange = (v: Value | undefined) => set(name, v);
        switch (param.type) {
          case "time_range":
            return (
              <TimeRangeFilter
                key={name}
                name={name}
                param={param}
                value={value}
                onChange={onChange}
              />
            );
          case "dimension":
            return (
              <DimensionFilter
                key={name}
                ws={ws}
                name={name}
                param={param}
                list={list}
                value={value}
                onChange={onChange}
              />
            );
          case "select":
            return (
              <ListFilter
                key={name}
                label={param.label ?? name}
                list={list}
                multiple={param.multiple ?? false}
                required={param.required ?? false}
                value={value}
                fallback={param.default ?? null}
                onChange={onChange}
              />
            );
          case "range":
            return (
              <RangeFilter
                key={name}
                name={name}
                param={param}
                list={list}
                value={value}
                onChange={onChange}
              />
            );
          case "boolean":
            return (
              <BooleanFilter
                key={name}
                name={name}
                param={param}
                value={value}
                onChange={onChange}
              />
            );
        }
      })}
      {crossed.map(({ model, dimension, values }) => (
        <button
          key={`${model}.${dimension}`}
          type="button"
          onClick={() =>
            onChange(withCrossFilter(search, model, dimension, []))
          }
          className="inline-flex h-7 max-w-64 items-center gap-1 rounded-md border border-input bg-background px-2 text-xs text-text-primary hover:bg-accent"
          title={`${bare(dimension)}: ${values.join(", ")}`}
          aria-label={`Remove the filter ${bare(dimension)}: ${values.join(", ")}`}
        >
          <span className="text-text-tertiary">{bare(dimension)}:</span>
          <span className="truncate">{values.map(String).join(", ")}</span>
          <X className="size-3 shrink-0" aria-hidden />
        </button>
      ))}
      {hasParameters(search) && (
        <button
          type="button"
          onClick={() => onChange(withoutParameters(search))}
          className="ml-auto inline-flex h-7 items-center gap-1 rounded-md px-2 text-xs text-text-tertiary hover:bg-accent hover:text-text-primary"
        >
          <X className="size-3" aria-hidden />
          Reset filters
        </button>
      )}
    </PageToolbar>
  );
}
