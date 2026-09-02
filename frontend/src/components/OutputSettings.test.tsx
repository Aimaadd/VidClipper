import { fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it } from "vitest";

import { OutputSettings } from "@/components/OutputSettings";
import { defaultOutputState, type OutputState } from "@/lib/render-spec";

/** Stateful harness so radio/switch changes actually re-render. */
function Harness({ initial }: { initial?: Partial<OutputState> }) {
  const [value, setValue] = useState<OutputState>({
    ...defaultOutputState(),
    ...initial,
  });
  return (
    <OutputSettings
      videoId="vid-1"
      startSeconds={12}
      value={value}
      onChange={setValue}
    />
  );
}

describe("OutputSettings", () => {
  it("defaults to Original and hides the vertical controls", () => {
    render(<Harness />);
    expect(
      screen.getByRole("radio", { name: "Original (16:9)" }).getAttribute(
        "aria-checked",
      ),
    ).toBe("true");
    expect(screen.queryByRole("radiogroup", { name: "Vertical layout" })).toBeNull();
  });

  it("shows layout picker, captions and region boxes when Vertical is chosen", () => {
    render(<Harness />);
    fireEvent.click(screen.getByRole("radio", { name: "Vertical (9:16)" }));

    expect(
      screen.getByRole("radiogroup", { name: "Vertical layout" }),
    ).toBeDefined();
    // Default layout is split, so both regions are editable.
    expect(screen.getByRole("button", { name: /Screen region/ })).toBeDefined();
    expect(screen.getByRole("button", { name: /Camera region/ })).toBeDefined();
    // Captions default on, so the preset picker is visible.
    expect(screen.getByRole("radiogroup", { name: "Caption style" })).toBeDefined();
  });

  it("drops the camera box and preset picker when they do not apply", () => {
    render(<Harness initial={{ mode: "vertical", captionsEnabled: false }} />);
    // The radio's accessible name includes its description text.
    fireEvent.click(screen.getByRole("radio", { name: /^Crop/ }));

    expect(screen.queryByRole("button", { name: /Camera region/ })).toBeNull();
    expect(screen.queryByRole("radiogroup", { name: "Caption style" })).toBeNull();
  });

  it("moves a focused region with the arrow keys", () => {
    render(<Harness initial={{ mode: "vertical", layout: "pip" }} />);
    const camera = screen.getByRole("button", { name: /Camera region/ });
    const before = camera.style.left;
    fireEvent.keyDown(camera, { key: "ArrowRight" });
    expect(camera.style.left).not.toBe(before);
  });

  it("shows the still-frame layout preview only in vertical mode", () => {
    render(<Harness />);
    expect(screen.queryByRole("img", { name: /layout/i })).toBeNull();

    fireEvent.click(screen.getByRole("radio", { name: "Vertical (9:16)" }));
    expect(screen.getByRole("img", { name: /layout/i })).toBeDefined();
    expect(screen.getByText(/still frame/)).toBeDefined();
  });

  it("announces the aspect lock on locked region boxes", () => {
    render(<Harness initial={{ mode: "vertical", layout: "pip" }} />);
    expect(
      screen.getByRole("button", { name: /Screen region.*aspect ratio locked/ }),
    ).toBeDefined();
    // pip camera stays free.
    expect(
      screen.getByRole("button", { name: /Camera region/ }).getAttribute(
        "aria-label",
      ),
    ).not.toMatch(/locked/);
  });
});
