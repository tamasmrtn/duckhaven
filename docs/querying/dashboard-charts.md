---
type: how-to
---

# Style a dashboard's charts

A chart's colours, stacking, overlays and axes are keys of its widget in the dashboard file. This page builds three
charts that use the common ones. [Chart options](../reference/dashboard-chart-options.md) lists every key.

## Before you begin

**You need:** the `writer` role in the workspace to save a draft, and the `owner` role to publish it.

The example carries its own rows in `VALUES`, so it runs without any tables.

## 1. Paste the example into a dashboard

Under **Dashboards**, create a dashboard, replace its file with this one and look at the preview.

```yaml
version: 1
name: chart-styles
title: Chart styles
style:
  colors:
    EMEA: "#2563eb"
    APAC: {light: "#9a3412", dark: "#fdba74"}
rows:
  - widgets:
      - id: monthly
        type: area
        title: Revenue by region
        sql: |
          SELECT * FROM (VALUES
            (DATE '2026-01-01', 'EMEA', 120), (DATE '2026-01-01', 'APAC', 80),
            (DATE '2026-02-01', 'EMEA', 150), (DATE '2026-02-01', 'APAC', 95),
            (DATE '2026-03-01', 'EMEA', 170), (DATE '2026-03-01', 'APAC', 140)
          ) AS t(month, region, revenue);
        columns: {x: month, y: [revenue], series: region}
        reference_lines:
          - {value: 250, label: Target}
        annotations:
          - {x: "2026-02-01", label: Launch}
      - id: margin
        type: combo
        title: Revenue and margin
        sql: |
          SELECT * FROM (VALUES
            (DATE '2026-01-01', 200, 0.21),
            (DATE '2026-02-01', 245, 0.24),
            (DATE '2026-03-01', 310, 0.19)
          ) AS t(month, revenue, margin);
        columns: {x: month, y: [revenue, margin]}
        formats:
          margin: {label: Margin, format: percent}
        measures:
          margin: {type: line, axis: right}
        y2_axis: {title: Margin, min: 0}
  - widgets:
      - id: products
        type: bar
        title: Largest products
        sql: |
          SELECT * FROM (VALUES
            ('Desks', 420), ('Chairs', 380), ('Lamps', 160), ('Shelves', 90), ('Rugs', 40)
          ) AS t(product, revenue);
        columns: {x: product, y: [revenue]}
        top: 3
        other: true
        color_rules:
          - {when: {column: revenue, op: lt, value: 200}, color: "#b91c1c"}
        labels: {show: true}
```

You see a stacked area with a dashed target line, bars of revenue with a margin line read against a right axis, and
three product bars followed by **Other**. The note under the bar chart says how many categories it holds.

## 2. Keep one colour for one value

`style.colors` names a colour for a value, and every chart on the dashboard uses it for that value's series. Give one
`#rrggbb` for both themes, or a `light` and `dark` pair. A widget's own `colors` outranks the dashboard's.

Change `EMEA` to `"#15803d"`. The area chart's EMEA series turns green.

## 3. Stack, or show shares

An area or a split bar stacks when its series add up. Add `stack: percent` to the `monthly` widget: each month fills
to 100%, and the tooltip gives both the value and the share. `stack: none` draws the series over or beside each other.

## 4. Limit what is drawn

`top` keeps a bar's largest categories and `other: true` sums the rest into one. The database does the cut, so the SQL
under the widget shows what ran. Set `top: 4` and a fourth product bar appears.

## If it goes wrong

- **`y2_axis sets the right axis, and no measure is on it.`** Put a measure there with
  `measures: {⟨column⟩: {axis: right}}`, or remove `y2_axis`.
- **`A bar starts at zero, since its length is its value, so its y_axis takes no min.`** Remove `min`, or draw a
  `line`, whose axis fits its values.
- **`An area fills down to zero, which a log axis does not have.`** Use a `line` for `scale: log`.
- **A note says colours are hard to see.** While you preview or view a draft, a colour under 3:1 contrast is named.
  Pick a darker or lighter shade for that theme.

## Related

- [Chart options](../reference/dashboard-chart-options.md): every key a line, area, bar or combo takes.
- [Pie, scatter and other chart types](../reference/dashboard-chart-types.md): an example of each.
- [Dashboard files](../reference/dashboard-spec.md): the rest of the file.
- [Dashboards](dashboards.md#reading-a-chart): tooltips, the legend and zoom for readers.
