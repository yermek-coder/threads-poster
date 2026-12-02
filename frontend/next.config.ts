import type { NextConfig } from "next";

// NB: rewrites are resolved at build time and baked into the standalone output,
// so BACKEND_URL must be set when running `next build` (see Dockerfile ARG).
const backendUrl = (process.env.BACKEND_URL ?? "http://localhost:8000").replace(/\/+$/, "");

const nextConfig: NextConfig = {
  output: "standalone",
  poweredByHeader: false,
  // Middleware then sees the same origin as the router, so its redirect Location stays
  // relative ("/login") instead of leaking the internal host behind a reverse proxy.
  skipMiddlewareUrlNormalize: true,
  eslint: { ignoreDuringBuilds: true },
  async rewrites() {
    // Proxied responses (including 302 from /api/auth/threads/*) are passed through as-is:
    // the Next proxy does not follow redirects, the browser does.
    return [{ source: "/api/:path*", destination: `${backendUrl}/api/:path*` }];
  },
};

export default nextConfig;
