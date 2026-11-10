import { afterEach, describe, expect, it, vi } from "vitest";

import {
  API_URL,
  connectUrl,
  createClip,
  disconnect,
  frameUrl,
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

describe("request headers", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("does not send Content-Type on GETs (keeps them simple CORS requests)", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ id: "clip-1" }), { status: 200 }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const { getClip } = await import("@/lib/api");
    await getClip("clip-1");

    const [, init] = fetchMock.mock.calls[0];
    expect(init.headers["Content-Type"]).toBeUndefined();
    expect(init.headers.Authorization).toBeUndefined();
  });

  it("sends Content-Type: application/json when a body is present", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ id: "v1" }), { status: 200 }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const { resolveVideo } = await import("@/lib/api");
    await resolveVideo("https://youtube.com/watch?v=x");

    const [, init] = fetchMock.mock.calls[0];
    expect(init.headers["Content-Type"]).toBe("application/json");
  });
});

describe("getAppConfig", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.resetModules();
  });

  it("fetches /api/config once and caches the result", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({ max_clip_seconds: 240, clip_retention_days: 14 }),
        { status: 200 },
      ),
    );
    vi.stubGlobal("fetch", fetchMock);

    vi.resetModules();
    const api = await import("@/lib/api");
    const first = await api.getAppConfig();
    const second = await api.getAppConfig();

    expect(first).toEqual({ max_clip_seconds: 240, clip_retention_days: 14 });
    expect(second).toBe(first);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0][0]).toBe(`${API_URL}/api/config`);
  });

  it("falls back to the defaults when the API is unreachable, then retries", async () => {
    const fetchMock = vi
      .fn()
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValue(
        new Response(
          JSON.stringify({ max_clip_seconds: 240, clip_retention_days: 14 }),
          { status: 200 },
        ),
      );
    vi.stubGlobal("fetch", fetchMock);

    vi.resetModules();
    const api = await import("@/lib/api");
    expect(await api.getAppConfig()).toEqual(api.DEFAULT_APP_CONFIG);
    // The failure is not cached: the next call reaches the API again.
    expect((await api.getAppConfig()).max_clip_seconds).toBe(240);
    expect(fetchMock).toHaveBeenCalledTimes(2);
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
    await createClip("vid-1", 0, 10);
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
    await createClip("vid-1", 0, 10, null);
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
    await createClip("vid-1", 5, 20, spec);
    const body = JSON.parse(fetchMock.mock.calls[0][1].body as string);
    expect(body.render_spec).toEqual(spec);
  });
});

describe("publish endpoints", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("connectUrl points at the API's OAuth redirect for the target", () => {
    expect(connectUrl("instagram")).toBe(`${API_URL}/api/connect/instagram`);
    expect(connectUrl("x")).toBe(`${API_URL}/api/connect/x`);
  });

  it("publishClip wraps targets in the request body", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValue(new Response(JSON.stringify([]), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    await publishClip("clip-1", [{ target: "x", caption: "hi" }]);

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe(`${API_URL}/api/clips/clip-1/publish`);
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body as string)).toEqual({
      targets: [{ target: "x", caption: "hi" }],
    });
  });

  it("disconnect tolerates a 204 with no body", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValue(new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", fetchMock);

    await expect(disconnect("instagram")).resolves.toBeUndefined();
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe(`${API_URL}/api/connections/instagram`);
    expect(init.method).toBe("DELETE");
  });
});

describe("getClips", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("batch-reads ids in one request", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValue(new Response(JSON.stringify([]), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    const { getClips } = await import("@/lib/api");
    await getClips(["a", "b"]);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0][0]).toBe(`${API_URL}/api/clips?ids=a,b`);
  });

  it("skips the request when there is no history", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);

    const { getClips } = await import("@/lib/api");
    expect(await getClips([])).toEqual([]);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
