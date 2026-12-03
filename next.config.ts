import type { NextConfig } from "next";

const config: NextConfig = {
  async rewrites() {
    // Vercel serves root api/*.py itself. Next.js only proxies Python locally.
    if (process.env.VERCEL === "1") return [];
    return [
      { source: "/api/youtube", destination: "http://127.0.0.1:4002/api/youtube" },
      { source: "/api/health", destination: "http://127.0.0.1:4002/api/health" },
    ];
  },
  experimental: { proxyTimeout: 300_000 },
};

export default config;
