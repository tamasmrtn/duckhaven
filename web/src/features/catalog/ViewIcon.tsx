import { createLucideIcon } from "lucide-react";

/** A view in lists and headers: a table, seen through a pair of glasses. */
export const ViewIcon = createLucideIcon("table-glasses", [
  [
    "rect",
    { x: "3", y: "2", width: "18", height: "11", rx: "2", key: "table" },
  ],
  ["path", { d: "M3 7h18", key: "header" }],
  ["path", { d: "M12 7v6", key: "column" }],
  ["circle", { cx: "7", cy: "18.5", r: "3", key: "left" }],
  ["circle", { cx: "17", cy: "18.5", r: "3", key: "right" }],
  ["path", { d: "M10 18c.6-1.2 3.4-1.2 4 0", key: "bridge" }],
]);
