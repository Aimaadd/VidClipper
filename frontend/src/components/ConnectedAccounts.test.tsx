import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ConnectedAccounts } from "@/components/ConnectedAccounts";
import { API_URL, type Connection, type PublishTarget } from "@/lib/api";

function conn(target: PublishTarget, overrides: Partial<Connection> = {}): Connection {
  return {
    target,
    configured: false,
    redirect_uri: `http://localhost:8000/api/connect/${target}/callback`,
    connected: false,
    can_publish: false,
    username: null,
    ...overrides,
  };
}

function stubConnections(connections: Connection[]) {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(new Response(JSON.stringify(connections), { status: 200 })),
  );
}

describe("ConnectedAccounts", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("links Connect to the platform's OAuth redirect when configured", async () => {
    stubConnections([conn("youtube", { configured: true }), conn("tiktok"), conn("x"), conn("instagram")]);
    render(<ConnectedAccounts />);

    const connectLinks = await screen.findAllByRole("button", { name: "Connect" });
    expect(connectLinks).toHaveLength(4);
    expect(connectLinks[0].getAttribute("href")).toBe(`${API_URL}/api/connect/youtube`);
  });

  it("opens the setup steps for a platform without an OAuth app", async () => {
    stubConnections([conn("youtube"), conn("tiktok"), conn("x"), conn("instagram")]);
    render(<ConnectedAccounts />);

    const [youtubeConnect] = await screen.findAllByRole("button", { name: "Connect" });
    expect(youtubeConnect.getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(youtubeConnect);

    expect(youtubeConnect.getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByText("http://localhost:8000/api/connect/youtube/callback")).toBeDefined();
    expect(screen.getByText(/GOOGLE_CLIENT_ID=/)).toBeDefined();
    expect(screen.getByRole("link", { name: "Google Cloud Console" })).toBeDefined();
  });

  it("explains the https requirement for Instagram on a local callback URL", async () => {
    stubConnections([conn("youtube"), conn("tiktok"), conn("x"), conn("instagram")]);
    render(<ConnectedAccounts />);

    const buttons = await screen.findAllByRole("button", { name: "Connect" });
    fireEvent.click(buttons[3]);

    expect(screen.getByText(/only accepts https callback URLs/)).toBeDefined();
    expect(screen.getByText(/INSTAGRAM_APP_ID=/)).toBeDefined();
  });

  it("offers Reconnect and Disconnect once connected", async () => {
    stubConnections([
      conn("youtube", { configured: true, connected: true, can_publish: true }),
      conn("tiktok"),
      conn("x"),
      conn("instagram"),
    ]);
    render(<ConnectedAccounts />);

    expect(await screen.findByRole("button", { name: "Reconnect" })).toBeDefined();
    expect(screen.getByRole("button", { name: "Disconnect" })).toBeDefined();
    expect(screen.getByText("Connected")).toBeDefined();
  });
});
