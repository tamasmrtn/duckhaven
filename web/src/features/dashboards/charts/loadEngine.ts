/** ECharts as its own chunk, fetched once, by the first chart on a page. */

export type Engine = typeof import("./engine");

let loaded: Engine | null = null;
let loading: Promise<Engine> | null = null;

export function loadEngine(): Promise<Engine> {
  loading ??= import("./engine").then((engine) => (loaded = engine));
  return loading;
}

export function loadedEngine(): Engine | null {
  return loaded;
}
