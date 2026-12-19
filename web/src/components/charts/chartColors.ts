/**
 * The categorical chart palette, shared by every chart in the app.
 *
 * Every value here was produced by running the palette validator (OKLCH lightness
 * band, chroma floor, CVD separation under simulated protanopia/deuteranopia,
 * a normal-vision separation floor, and contrast against the surface) against
 * DuckHaven's own surfaces — `--bg-surface` #f8fafc light, #111827 dark. None of
 * it is eyeballed, and the light and dark columns are separately validated rather
 * than one being an automatic flip of the other.
 *
 * A chart that needs named colours (a state, an outcome) picks slots from
 * `SERIES` and validates them in the order it draws them; see the monitoring
 * page's `chartColors` for examples.
 */

export interface ChartColor {
  light: string;
  dark: string;
}

/**
 * Categorical series identity, in fixed order. Slot N is always the same hue for
 * the same series — never reassigned when a filter changes how many series exist,
 * which would repaint the survivors and silently change what a colour means.
 *
 * Every slot clears 3:1 against the surface in both modes, so no mark depends on
 * a label to be seen. Aqua, yellow and magenta (slots 2–4) take a darker step in
 * light mode for that: the brighter steps measured 2.69, 2.07 and 2.57 on the
 * light surface. Each keeps its hue, so a series reads as the same colour in both
 * modes. Worst adjacent pair: ΔE 9.0 under CVD and 17.4 unsimulated in light
 * mode, 8.4 and 19.3 in dark.
 */
export const SERIES: ChartColor[] = [
  { light: "#2a78d6", dark: "#3987e5" },
  { light: "#eb6834", dark: "#d95926" },
  { light: "#05a26f", dark: "#199e70" },
  { light: "#bd7f03", dark: "#c98500" },
  { light: "#d76c95", dark: "#d55181" },
  { light: "#008300", dark: "#008300" },
  { light: "#4a3aa7", dark: "#9085e9" },
  { light: "#e34948", dark: "#e66767" },
];

/**
 * A series with no slot of its own: past the eighth, a chart draws the rest in
 * this grey rather than reuse a slot, so no two series ever share a hue. It
 * clears 3:1 against the surface in both modes (3.51 light, 3.67 dark), so a
 * grey line is still seen, and it recedes behind every slot.
 */
export const NEUTRAL: ChartColor = { light: "#7c8698", dark: "#6b7280" };

/**
 * Resolve a colour for the active theme.
 *
 * Recharts wants a concrete value for `fill`/`stroke` — it cannot take a
 * `var(--token)` for anything it also has to read back (it computes derived
 * colours for active/hover states), so the theme is resolved here instead of in
 * CSS. Pair with `useIsDark`, which re-renders on a theme change.
 */
export function resolve(color: ChartColor, dark: boolean): string {
  return dark ? color.dark : color.light;
}

/** The chart surface each theme draws on: `--bg-surface` in styles/tokens.css. */
const SURFACE = { light: "#f8fafc", dark: "#111827" };
/** The ink text takes there: `--text-primary`. */
const INK = { light: "#0f172a", dark: "#f1f5f9" };

function channels(hex: string): number[] {
  return [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
}

/** WCAG 2 contrast between two `#rrggbb` colours. */
export function contrast(a: string, b: string): number {
  const luminance = (hex: string) => {
    const [r, g, b] = channels(hex).map((v) => {
      const c = v / 255;
      return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
    });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

/**
 * A series colour as text can take it: the colour itself where it reads at
 * 4.5:1 on the chart surface, otherwise mixed toward the theme's ink, a tenth
 * at a time, until it does. A pale series colour names its line in a deeper
 * shade of itself rather than in grey.
 */
export function legible(color: string, dark: boolean, ratio = 4.5): string {
  if (!/^#[0-9a-f]{6}$/i.test(color)) return color;
  const surface = resolve(SURFACE, dark);
  const ink = channels(resolve(INK, dark));
  const from = channels(color);
  for (let step = 0; step <= 10; step++) {
    const t = step / 10;
    const mixed = `#${from
      .map((v, i) =>
        Math.round(v + (ink[i] - v) * t)
          .toString(16)
          .padStart(2, "0"),
      )
      .join("")}`;
    if (contrast(mixed, surface) >= ratio) return mixed;
  }
  return resolve(INK, dark);
}

/**
 * A colour a file chose, as a line or a bar can take it: kept where it reads
 * at 3:1 on the chart surface (WCAG 1.4.11), otherwise drawn in the nearest
 * shade of itself that does. A navy picked on a white page would be 1.7:1 on
 * the dark surface; here it comes out a lighter blue, not a line that vanishes.
 */
export function visible(color: string, dark: boolean): string {
  return legible(color, dark, 3);
}
