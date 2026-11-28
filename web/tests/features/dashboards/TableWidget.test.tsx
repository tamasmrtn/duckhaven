import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { TableWidget } from "@/features/dashboards/widgets/TableWidget";

describe("TableWidget", () => {
  it("reads a column as its format says, under its label", () => {
    render(
      <TableWidget
        label="Laps"
        truncated={false}
        columns={[
          { name: "driver", type: "VARCHAR", role: null },
          {
            name: "lap_duration",
            type: "DOUBLE",
            role: null,
            label: "Lap time",
            format: "duration",
            style: "clock",
            decimals: 3,
          },
          { name: "share", type: "DOUBLE", role: null, decimals: 1 },
        ]}
        data={[["VER", 81.346, 0.25]]}
      />,
    );

    expect(
      screen.getAllByRole("columnheader").map((th) => th.textContent),
    ).toEqual(["driver", "Lap time", "share"]);
    expect(screen.getAllByRole("cell").map((td) => td.textContent)).toEqual([
      "VER",
      "1:21.346",
      "0.3",
    ]);
  });
});
