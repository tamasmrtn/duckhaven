import { describe, expect, it } from "vitest";
import { render, screen } from "@tests/utils";
import { TextWidget } from "@/features/dashboards/widgets/TextWidget";

describe("TextWidget", () => {
  it("fills parameter values into its text", () => {
    render(
      <TextWidget
        markdown={"Weeks of **$season**, $$5 entry, $other"}
        texts={{ season: "Summer" }}
      />,
    );
    expect(screen.getByText("Summer").tagName).toBe("STRONG");
    expect(screen.getByText(/\$5 entry, \$other/)).toBeVisible();
  });

  it("leaves code and where a link goes as written", () => {
    render(
      <TextWidget
        markdown={"Write `$season`. See [the $season page](https://x.test/$season)."}
        texts={{ season: "Summer" }}
      />,
    );
    expect(screen.getByText("$season").tagName).toBe("CODE");
    const link = screen.getByRole("link", { name: "the Summer page" });
    expect(link).toHaveAttribute("href", "https://x.test/$season");
  });

  it("shows a value as text, never as Markdown or a link", () => {
    render(
      <TextWidget
        markdown="Source: $site"
        texts={{ site: "[click](https://evil.test) www.example.com" }}
      />,
    );
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
    expect(
      screen.getByText("Source: [click](https://evil.test) www.example.com"),
    ).toBeVisible();
  });

  it("shows names as written where there are no values", () => {
    render(<TextWidget markdown="Weeks of $season" />);
    expect(screen.getByText("Weeks of $season")).toBeVisible();
  });
});
