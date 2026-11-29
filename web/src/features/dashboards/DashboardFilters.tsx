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
  TimeRangeParameterSpec,
} from "@/types/dashboard";
import { cn } from "@/utils";
import {
  hasParameters,
  MAX_VALUES,
  sameChoice,
  searchKey,
  TIME_PRESETS,
  withoutParameters,
  withParameter,
  type DashboardSearch,
  type ParameterValue,
} from "./params";

/** The select value standing for a window the file spells out. */
const DEFAULT = "__default__";
/** The select value standing for "no filter". */
const ALL = "__all__";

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
  return (
    <Select
      value={current}
      onValueChange={(v) =>
        // Choosing what the file sets leaves the URL.
        onChange(v === fallback ? undefined : v === ALL ? null : v)
      }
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
              {current}
            </SelectItem>
          )}
      </SelectContent>
    </Select>
  );
}

function DimensionFilter({
  ws,
  name,
  param,
  value,
  onChange,
}: {
  ws: string;
  name: string;
  param: DimensionParameterSpec;
  value: Value | undefined;
  onChange: (value: Value | undefined) => void;
}) {
  const { data: model } = useSemanticModel(ws, param.model);
  const dimension = model?.dimensions.find((d) => d.name === param.dimension);
  const label = param.label ?? dimension?.display_name ?? name;
  const effective = value === undefined ? (param.default ?? null) : value;
  // Choosing what the file sets leaves the URL; anything else is written there.
  const choose = (next: Value) =>
    onChange(sameChoice(next, param.default ?? null) ? undefined : next);
  const [draft, setDraft] = useState<string | null>(null);

  const values = dimension?.sample_values ?? [];
  if (param.multiple) {
    const held: Scalar[] = Array.isArray(effective)
      ? effective
      : effective == null
        ? []
        : [effective];
    const chooseAll = (next: Scalar[]) =>
      choose(next.length === 0 ? null : next);
    return values.length === 0 ? (
      <ChipInput label={label} values={held} onChange={chooseAll} />
    ) : (
      <MultiSelect
        label={label}
        options={values}
        values={held}
        onChange={chooseAll}
      />
    );
  }
  if (values.length === 0) {
    // Nothing to list: type a value instead.
    const commit = () => {
      if (draft === null) return;
      choose(draft.trim() === "" ? null : draft.trim());
      setDraft(null);
    };
    return (
      <label className="flex items-center gap-1.5 text-xs">
        <span className="text-text-tertiary">{label}:</span>
        <Input
          value={draft ?? (effective == null ? "" : String(effective))}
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

  const current = effective == null ? ALL : String(effective);
  const options =
    values.includes(current) || current === ALL ? values : [current, ...values];
  return (
    <Select value={current} onValueChange={(v) => choose(v === ALL ? null : v)}>
      <SelectTrigger aria-label={label} className="h-7 w-auto gap-1.5 text-xs">
        <span className="text-text-tertiary">{label}:</span>
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={ALL} className="text-xs">
          All
        </SelectItem>
        {options.map((v) => (
          <SelectItem key={v} value={v} className="text-xs">
            {v}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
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
  values,
  onChange,
}: {
  label: string;
  options: string[];
  values: Scalar[];
  onChange: (next: Scalar[]) => void;
}) {
  const held = values.map(String);
  const [draft, setDraft] = useState<string[] | null>(null);
  const current = draft ?? held;
  // A value the address holds that the list lacks still shows, to take it out.
  const listed = [...held.filter((v) => !options.includes(v)), ...options];
  const original = new Map(values.map((v) => [String(v), v]));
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
  return (
    <Popover open={draft !== null} onOpenChange={openChange}>
      <PopoverTrigger asChild>
        <Button
          variant="outline"
          role="combobox"
          aria-expanded={draft !== null}
          aria-label={label}
          className="h-7 max-w-64 gap-1.5 px-3 text-xs font-normal"
        >
          <span className="text-text-tertiary">{label}:</span>
          <span className="truncate">{summary(current)}</span>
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
              No match.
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
              {listed.map((v) => (
                <CommandItem
                  key={v}
                  value={v}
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
                  {v}
                </CommandItem>
              ))}
            </CommandGroup>
          </CommandList>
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
  value,
  onChange,
}: {
  name: string;
  param: RangeParameterSpec;
  value: Value | undefined;
  onChange: (value: Value | undefined) => void;
}) {
  const label = param.label ?? name;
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
  // The server keeps an end inside min and max, and so does the slider.
  const clamp = (n: number) => Math.min(Math.max(n, param.min), param.max);
  const current = [clamp(given[0]), clamp(given[1])];
  // Where the thumbs are while a pointer drags them. A key commits each step
  // at once, so it needs none, and Radix reports a key's commit before its
  // change, which would leave a stale position behind.
  const [moving, setMoving] = useState<number[]>();
  const keyed = useRef(false);
  const shown = moving ?? current;
  return (
    <div className="flex items-center gap-2 text-xs">
      <span className="text-text-tertiary">{label}:</span>
      <Slider
        className="w-32"
        min={param.min}
        max={param.max}
        step={param.step ?? 1}
        value={shown}
        onKeyDown={() => (keyed.current = true)}
        onPointerDown={() => (keyed.current = false)}
        onValueChange={(v) => {
          if (!keyed.current) setMoving(v);
        }}
        onValueCommit={(v) => {
          setMoving(undefined);
          const next = [v[0], v[1]];
          const same = next[0] === fallback[0] && next[1] === fallback[1];
          onChange(same ? undefined : next);
        }}
        thumbLabels={[`${label}, from`, `${label}, to`]}
      />
      <span className="tabular-nums text-text-secondary">
        {shown[0]}–{shown[1]}
      </span>
    </div>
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
  return (
    <div className="flex items-center gap-1.5 text-xs">
      <Checkbox
        id={id}
        checked={checked}
        onCheckedChange={(c) => {
          const next = c === true;
          onChange(next === fallback ? undefined : next);
        }}
      />
      <label htmlFor={id} className="text-text-secondary">
        {param.label ?? name}
      </label>
    </div>
  );
}

/**
 * The dashboard's parameters, in one row above every widget they scope. Each
 * choice is kept in the URL, so a filtered view can be bookmarked and shared.
 */
export function DashboardFilters({
  ws,
  parameters,
  search,
  onChange,
}: {
  ws: string;
  parameters: Record<string, ParameterSpec>;
  search: DashboardSearch;
  onChange: (next: DashboardSearch) => void;
}) {
  const entries = Object.entries(parameters);
  if (entries.length === 0) return null;
  const set = (name: string, value: Value | undefined) =>
    onChange(withParameter(search, name, value));
  return (
    <PageToolbar>
      {entries.map(([name, param]) => {
        const value = search[searchKey(name)];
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
                value={value}
                onChange={onChange}
              />
            );
          case "range":
            return (
              <RangeFilter
                key={name}
                name={name}
                param={param}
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
      {hasParameters(search) && (
        <button
          type="button"
          onClick={() => onChange(withoutParameters(search))}
          className="ml-auto inline-flex items-center gap-1 text-2xs text-text-tertiary hover:text-text-primary"
        >
          <X className="size-3" aria-hidden />
          Reset filters
        </button>
      )}
    </PageToolbar>
  );
}
