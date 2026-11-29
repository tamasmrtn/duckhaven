import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { TableWidget } from "@/features/dashboards/widgets/TableWidget";

describe("TableWidget", () => {
  it("reads a column as its format says, under its label", () => {
    render(
      <TableWidget
        label="Weeks"
        truncated={false}
        columns={[
          { name: "store", type: "VARCHAR", role: null },
          {
            name: "wait_time",
            type: "DOUBLE",
            role: null,
            label: "Wait time",
            format: "duration",
            style: "clock",
            decimals: 3,
          },
          { name: "share", type: "DOUBLE", role: null, decimals: 1 },
        ]}
        data={[["ROM", 81.346, 0.25]]}
      />,
    );

    expect(
      screen.getAllByRole("columnheader").map((th) => th.textContent),
    ).toEqual(["store", "Wait time", "share"]);
    expect(screen.getAllByRole("cell").map((td) => td.textContent)).toEqual([
      "ROM",
      "1:21.346",
      "0.3",
    ]);
  });
});
