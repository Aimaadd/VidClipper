import { afterEach, describe, expect, it, vi } from "vitest";

import {
  API_URL,
  createClip,
  disconnectInstagram,
  frameUrl,
  instagramConnectUrl,
  publishClip,
} from "@/lib/api";
import type { RenderSpec } from "@/lib/render-spec";

describe("frameUrl", () => {
  it("builds the preview frame endpoint with whole seconds", () => {
    expect(frameUrl("vid-1", 12)).toBe(`${API_URL}/api/videos/vid-1/frame?t=12`);
    expect(frameUrl("vid-1", 12.9)).toBe(`${API_URL}/api/videos/vid-1/frame?t=12`);
  });

  it("clamps negative times to zero", () => {
    expect(frameUrl("vid-1", -3)).toBe(`${API_URL}/api/videos/vid-1/frame?t=0`);
  });
});

describe("createClip render_spec wiring", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  function stubFetch() {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ id: "clip-1" }), { status: 200 }),
    );
    vi.stubGlobal("fetch", fetchMock);
    return fetchMock;
  }

  it("omits render_spec entirely on the original 16:9 path", async () => {
    const fetchMock = stubFetch();
    await createClip("vid-1", 0, 10, "tok");
    const body = JSON.parse(fetchMock.mock.calls[0][1].body as string);
    expect(body).toEqual({
      video_id: "vid-1",
      start_seconds: 0,
      end_seconds: 10,
    });
    expect("render_spec" in body).toBe(false);
  });

  it("treats an explicit null spec as the original path", async () => {
    const fetchMock = stubFetch();
    await createClip("vid-1", 0, 10, "tok", null);
    const body = JSON.parse(fetchMock.mock.calls[0][1].body as string);
    expect("render_spec" in body).toBe(false);
  });

  it("sends render_spec verbatim for vertical clips", async () => {
    const fetchMock = stubFetch();
    const spec: RenderSpec = {
      layout: "pip",
      regions: {
        screen: { x: 0, y: 0, w: 1, h: 1 },
        camera: { x: 0.02, y: 0.6, w: 0.25, h: 0.35 },
      },
      captions: { enabled: true, preset: "bold_center" },
    };
    await createClip("vid-1", 5, 20, "tok", spec);
    const body = JSON.parse(fetchMock.mock.calls[0][1].body as string);
    expect(body.render_spec).toEqual(spec);
  });
});

describe("publish endpoints", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("instagramConnectUrl points at the API redirect endpoint", () => {
    expect(instagramConnectUrl()).toBe(`${API_URL}/api/connect/instagram`);
  });

  it("publishClip wraps targets in the request body with the bearer token", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValue(new Response(JSON.stringify([]), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    await publishClip("clip-1", [{ target: "x", caption: "hi" }], "tok");

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe(`${API_URL}/api/clips/clip-1/publish`);
    expect(init.method).toBe("POST");
    expect(init.headers.Authorization).toBe("Bearer tok");
    expect(JSON.parse(init.body as string)).toEqual({
      targets: [{ target: "x", caption: "hi" }],
    });
  });

  it("disconnectInstagram tolerates a 204 with no body", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValue(new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", fetchMock);

    await expect(disconnectInstagram("tok")).resolves.toBeUndefined();
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe(`${API_URL}/api/connections/instagram`);
    expect(init.method).toBe("DELETE");
  });
});
