import type { NextConfig } from "next";

const contentPolicy = "default-src 'self'; object-src 'none'; frame-ancestors 'self'; base-uri 'self'; form-action 'self'; script-src 'self' 'unsafe-inline'; frame-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; worker-src 'self' blob:";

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
        { key: "Content-Security-Policy", value: contentPolicy },
      ],
    }, ...["students", "people"].map(directory => ({
      source: `/${directory}/:person/review/:document/edit/:version`,
      headers: [{
        key: "Content-Security-Policy",
        value: contentPolicy.replace("script-src 'self' 'unsafe-inline'", "script-src 'self' 'unsafe-inline' 'wasm-unsafe-eval'"),
      }],
    }))];
  },
};
export default config;
