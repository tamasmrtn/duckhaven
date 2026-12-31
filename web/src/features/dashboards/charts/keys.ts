import type { KeyboardEvent } from "react";

/** The keys that ask what to do with a mark, as a right-click does. */
export const isMenuKey = (e: KeyboardEvent) =>
  e.key === "ContextMenu" || (e.key === "F10" && e.shiftKey);
