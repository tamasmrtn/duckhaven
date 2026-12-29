import { describe, it, expect } from "vitest";
import { pickVerb } from "@/features/assistant/statusVerbs";

describe("pickVerb", () => {
  it("cycles through a tool's own pool by tick", () => {
    const a = pickVerb("run_sql", 0);
    const b = pickVerb("run_sql", 1);
    expect(a).not.toBe(b);
    // Deterministic: the same (tool, tick) always picks the same word.
    expect(pickVerb("run_sql", 0)).toBe(a);
  });

  it("never interpolates a table or column name", () => {
    for (let tick = 0; tick < 30; tick++) {
      for (const tool of [
        "run_sql",
        "describe_table",
        "list_tables",
        null,
        "some_unknown_tool",
      ]) {
        const word = pickVerb(tool, tick);
        expect(word).not.toMatch(/`/);
        expect(word.toLowerCase()).not.toContain("profiling");
      }
    }
  });

  it("falls back to the general pool for an unmapped or absent tool", () => {
    expect(() => pickVerb(null, 0)).not.toThrow();
    expect(() => pickVerb("some_unknown_tool", 0)).not.toThrow();
  });

  it("wraps around once the tick exceeds the pool size", () => {
    const first = pickVerb("describe_table", 0);
    let size = 1;
    // Bounded, so a rotation that stops wrapping fails instead of hanging.
    while (size < 50 && pickVerb("describe_table", size) !== first) size++;
    expect(size).toBeLessThan(50);
    expect(pickVerb("describe_table", size + 1)).toBe(
      pickVerb("describe_table", 1),
    );
  });

  it("has its own words for every assistant tool", () => {
    const tools = [
      "list_catalogs",
      "list_schemas",
      "list_tables",
      "describe_table",
      "get_table_lineage",
      "run_sql",
      "get_query_result",
      "search_semantic",
      "get_semantic_model",
      "query_metric",
      "explain_metric",
      "get_worksheet_sql",
      "get_worksheet_selection",
      "propose_sql_edit",
      "read_doc_page",
      "search_docs",
      "list_dashboards",
      "get_dashboard",
      "get_dashboard_schema",
      "run_widget",
      "preview_widgets",
      "show_chart",
      "propose_dashboard_changes",
    ];
    for (const tool of tools) {
      expect(pickVerb(tool, 0), tool).not.toBe(pickVerb(null, 0));
    }
  });
});
