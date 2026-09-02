import { ImageResponse } from "next/og";

export const size = { width: 180, height: 180 };
export const contentType = "image/png";

// Same mark as icon.svg, on a solid background (iOS applies its own mask,
// so apple touch icons must not rely on transparency).
export default function AppleIcon() {
  return new ImageResponse(
    (
      <div
        style={{
          width: "100%",
          height: "100%",
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          background: "#0a0a0a",
        }}
      >
        <svg width="124" height="124" viewBox="0 0 32 32">
          <g
            fill="none"
            stroke="#fafafa"
            strokeWidth="3"
            strokeLinecap="square"
          >
            <path d="M10 4.5H5.5V27.5H10" />
            <path d="M22 4.5H26.5V27.5H22" />
          </g>
          <path fill="#f2716a" d="M13 10.5L23 16L13 21.5Z" />
        </svg>
      </div>
    ),
    size,
  );
}
