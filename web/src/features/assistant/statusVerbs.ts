// Whimsical "still working" status words shown between Send and the first
// token/tool call, and while a tool call is in flight. Duck idioms doubling as
// data-domain terms (dabbling, upending, migrating) so the wait reads as
// DuckHaven's voice rather than generic chatbot flavor text — deliberately
// never interpolates the specific table/column being touched, so a status
// like "Profiling `customers`…" can't read as profiling a named data subject.
// Shared by the three "listing" tools so the pools can't drift out of sync.
const LIST_VERBS = [
  "Waddling through the catalog…",
  "Scouting the shoreline…",
  "Herding the ducklings…",
  "Peeking into the nests…",
  "Flapping around the harbor…",
  "Counting the ducklings…",
];

const DASHBOARD_VERBS = [
  "Circling back to the nest…",
  "Taking a duck's-eye view…",
  "Gazing across the harbor…",
];

const VERB_POOLS: Record<string, string[]> = {
  run_sql: [
    "Quacking the numbers…",
    "Diving for rows…",
    "Paddling upstream…",
    "Quacking through joins…",
    "Dunking for numbers…",
    "Churning up the pond…",
    "Paddling across the cove…",
  ],
  list_catalogs: LIST_VERBS,
  list_schemas: LIST_VERBS,
  list_tables: LIST_VERBS,
  describe_table: [
    "Preening the schema…",
    "Dabbling in the data…",
    "Inspecting every feather…",
    "Peering under the pond…",
    "Sizing up each duckling…",
  ],
  get_query_result: [
    "Surfacing results…",
    "Bobbing along…",
    "Bringing the catch to the nest…",
    "Paddling back to the haven…",
  ],
  get_table_lineage: [
    "Tracing the stream…",
    "Following the flow upriver…",
    "Following the duckling trail…",
    "Retracing webbed footprints…",
  ],
  get_worksheet_sql: [
    "Dabbling in the data…",
    "Dipping a bill into your SQL…",
    "Taking a duck's-eye view…",
  ],
  get_worksheet_selection: [
    "Dabbling in the data…",
    "Pecking at your selection…",
    "Taking a duck's-eye view…",
  ],
  propose_sql_edit: [
    "Drafting a nest…",
    "Nesting the answer…",
    "Arranging the nest twigs…",
    "Smoothing some feathers…",
  ],
  search_semantic: [
    "Consulting the flock…",
    "Looking up what that means…",
    "Asking around the pond…",
    "Listening for the right quack…",
  ],
  get_semantic_model: [
    "Reading the definitions…",
    "Consulting the flock…",
    "Studying the pecking order…",
  ],
  query_metric: [
    "Measuring by the book…",
    "Quacking the agreed numbers…",
    "Diving for rows…",
    "Counting the duck eggs…",
  ],
  explain_metric: [
    "Reading the definitions…",
    "Checking what counts…",
    "Cracking open the egg…",
  ],
  read_doc_page: [
    "Leafing through the manual…",
    "Checking the handbook…",
    "Reading the harbor rules…",
  ],
  search_docs: [
    "Pecking through the pages…",
    "Rummaging through the nest…",
    "Foraging around the harbor…",
  ],
  list_dashboards: [
    "Surveying the pond…",
    "Watching from the lighthouse…",
    "Scouting the shoreline…",
  ],
  get_dashboard: DASHBOARD_VERBS,
  get_dashboard_schema: [
    "Studying the nest plans…",
    "Reading the harbor chart…",
  ],
  run_widget: [
    "Dunking for numbers…",
    "Quacking the numbers…",
    "Diving for rows…",
  ],
  preview_widgets: ["Testing the pond water…", "Trying on new plumage…"],
  show_chart: [
    "Getting the ducks in a row…",
    "Sketching with a tail feather…",
    "Fluffing the chart's feathers…",
  ],
  propose_dashboard_changes: [
    "Rearranging the nest…",
    "Getting the ducks in a row…",
    "Preening the layout…",
  ],
};

// Shown before the first tool call arrives, or for a tool with no dedicated pool.
const FALLBACK_POOL = [
  "Migrating data…",
  "Upending for insights…",
  "Quacking the numbers…",
  "Waddling through the catalog…",
  "Preening the schema…",
  "Dabbling in the data…",
  "Surfacing results…",
  "Drafting a nest…",
  "Paddling furiously underneath…",
  "Taking a duck's-eye view…",
  "Getting the ducks in a row…",
  "Ruffling some feathers…",
  "Docking at the haven…",
  "Warming up the duck eggs…",
  "Settling into the nest…",
  "Shaking off the pond water…",
  "Flapping into formation…",
  "Dropping anchor in the cove…",
];

function poolFor(tool: string | null): string[] {
  if (tool && VERB_POOLS[tool]) return VERB_POOLS[tool];
  return FALLBACK_POOL;
}

/** The status word for a tool (or the fallback pool before one starts), picked
 * deterministically from a rotation tick so it's testable without real timers. */
export function pickVerb(tool: string | null, tick: number): string {
  const pool = poolFor(tool);
  return pool[tick % pool.length];
}
