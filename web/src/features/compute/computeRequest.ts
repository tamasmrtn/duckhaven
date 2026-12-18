import { useSyncExternalStore } from "react";
import { ApiError } from "@/api/client";

/**
 * Whether `err` means "this needs running compute, and none is": what the catalog's
 * sample, recount and DuckLake DDL, maintenance and exports answer while nothing
 * runs. Those never start compute themselves; the Start compute dialog does.
 */
export function isComputeRequired(err: unknown): err is ApiError {
  if (!(err instanceof ApiError)) return false;
  if (err.code === "no_compute_available") return true;
  const reason = err.details?.reason;
  return (
    err.code === "default_compute_unavailable" &&
    (reason === "stopped" || reason === "starting")
  );
}

// One pending request app-wide: the dialog is mounted once, in the app shell.
let current: { message: string } | null = null;
// Kept past dismissal: the dialog hands focus back to it as it closes.
let opener: HTMLElement | null = null;
const listeners = new Set<() => void>();

function emit() {
  for (const listener of listeners) listener();
}

/**
 * Opens the Start compute dialog, explaining why with `message`. The control
 * that had focus is remembered, so closing the dialog can hand focus back to it.
 */
export function requestCompute(message: string) {
  const active = document.activeElement;
  opener =
    active instanceof HTMLElement && active !== document.body ? active : null;
  current = { message };
  emit();
}

/**
 * The app's mutation error hook: an action refused because no compute runs
 * offers to start some. Reads offer it where they show their error instead.
 */
export function offerComputeOnError(err: unknown) {
  if (isComputeRequired(err)) requestCompute(err.message);
}

/** The control that had focus when the dialog opened, once. */
export function takeComputeOpener(): HTMLElement | null {
  const el = opener;
  opener = null;
  return el;
}

export function dismissComputeRequest() {
  current = null;
  emit();
}

export function useComputeRequest() {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => current,
  );
}
