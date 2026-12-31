/**
 * The colours and type a chart's canvas draws with. A canvas cannot read a CSS
 * variable, so these mirror `styles/tokens.css`; a test keeps them equal.
 */

export interface ChartTheme {
  dark: boolean;
  surface: string;
  elevated: string;
  textPrimary: string;
  textSecondary: string;
  textTertiary: string;
  borderSubtle: string;
  borderStrong: string;
  success: string;
  failed: string;
  font: string;
}

const FONT = "Inter, system-ui, sans-serif";

export const THEMES: Record<"light" | "dark", ChartTheme> = {
  light: {
    dark: false,
    surface: "#f8fafc",
    elevated: "#ffffff",
    textPrimary: "#0f172a",
    textSecondary: "#475569",
    textTertiary: "#5b6b82",
    borderSubtle: "#e2e8f0",
    borderStrong: "#cbd5e1",
    success: "#15803d",
    failed: "#dc2626",
    font: FONT,
  },
  dark: {
    dark: true,
    surface: "#111827",
    elevated: "#1f2937",
    textPrimary: "#f1f5f9",
    textSecondary: "#94a3b8",
    textTertiary: "#8b9bb0",
    borderSubtle: "#1f2937",
    borderStrong: "#374151",
    success: "#22c55e",
    failed: "#f87171",
    font: FONT,
  },
};

export function chartTheme(dark: boolean): ChartTheme {
  return dark ? THEMES.dark : THEMES.light;
}
