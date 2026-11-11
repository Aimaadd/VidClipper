import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // Self-contained server bundle for the production image (Dockerfile).
  output: "standalone",
};

export default nextConfig;
