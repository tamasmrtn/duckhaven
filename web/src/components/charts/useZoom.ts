import { useReducer } from "react";

/**
 * Drag across a chart to zoom to that stretch of its x axis; a click (no drag)
 * selects the point under it. One gesture for every chart that zooms: the
 * monitoring panels, over time, and a dashboard's lines, over their points.
 *
 * A pure reducer, so the gesture logic is tested without a rendered chart.
 */
export interface ZoomState {
  // Where on the x axis the pointer went down, and where it is now: epoch ms
  // on a time axis, or a point's index.
  anchor: number | null;
  current: number | null;
}

export type ZoomAction =
  | { type: "down"; at: number }
  | { type: "move"; at: number }
  | { type: "cancel" };

export type ZoomOutcome =
  | { kind: "zoom"; from: number; to: number }
  | { kind: "select"; at: number }
  | { kind: "none" };

export const IDLE: ZoomState = { anchor: null, current: null };

export function zoomReducer(state: ZoomState, action: ZoomAction): ZoomState {
  switch (action.type) {
    case "down":
      return { anchor: action.at, current: action.at };
    case "move":
      return state.anchor === null ? state : { ...state, current: action.at };
    case "cancel":
      return IDLE;
  }
}

/**
 * What releasing the pointer means. A drag narrower than `min` is a click that
 * wobbled, and selects rather than zooming into a sliver.
 */
export function release(
  state: ZoomState,
  at: number | null,
  min: number,
): ZoomOutcome {
  if (state.anchor === null) return { kind: "none" };
  const end = at ?? state.current ?? state.anchor;
  const from = Math.min(state.anchor, end);
  const to = Math.max(state.anchor, end);
  if (to - from >= min) return { kind: "zoom", from, to };
  return { kind: "select", at: state.anchor };
}

/** The live drag selection, or null when there is nothing worth drawing. */
export function selection(state: ZoomState): [number, number] | null {
  if (state.anchor === null || state.current === null) return null;
  if (state.anchor === state.current) return null;
  return [
    Math.min(state.anchor, state.current),
    Math.max(state.anchor, state.current),
  ];
}

export function useZoom() {
  return useReducer(zoomReducer, IDLE);
}
