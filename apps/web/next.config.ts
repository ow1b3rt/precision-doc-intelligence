import type { NextConfig } from "next";

const config: NextConfig = {
  output: "standalone",
  experimental: { proxyClientMaxBodySize: "255mb" },
  async rewrites() {
    return [{
      source: "/api/v1/:path*",
      destination: `${process.env.API_UPSTREAM ?? "http://127.0.0.1:8000"}/api/v1/:path*`,
    }];
  },
  async headers() {
    return [{
      source: "/:path*",
      headers: [
        { key: "Referrer-Policy", value: "no-referrer" },
        { key: "X-Content-Type-Options", value: "nosniff" },
        { key: "X-Frame-Options", value: "SAMEORIGIN" },
        { key: "Content-Security-Policy", value: "default-src 'self'; object-src 'none'; frame-ancestors 'self'; base-uri 'self'; form-action 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; worker-src 'self' blob:" },
      ],
    }];
  },
};
export default config;
