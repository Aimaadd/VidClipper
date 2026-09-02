import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { Slider } from "@/components/ui/slider";
import { formatTime } from "@/lib/format";

describe("Slider", () => {
  it("renders a formatted label above each thumb when formatLabel is set", () => {
    render(
      <Slider
        min={0}
        max={600}
        value={[75, 210]}
        formatLabel={(v) => formatTime(v)}
        onValueChange={() => {}}
      />,
    );

    expect(screen.getByText("1:15")).toBeDefined();
    expect(screen.getByText("3:30")).toBeDefined();
  });

  it("names each thumb input via getThumbAriaLabel", () => {
    render(
      <Slider
        min={0}
        max={600}
        value={[0, 60]}
        getThumbAriaLabel={(index) => (index === 0 ? "Start" : "End")}
        onValueChange={() => {}}
      />,
    );

    expect(screen.getByLabelText("Start")).toBeDefined();
    expect(screen.getByLabelText("End")).toBeDefined();
  });
});
