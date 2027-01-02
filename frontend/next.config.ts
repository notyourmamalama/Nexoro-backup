import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  /* config options here */
  cacheComponents: true,
  partialPrefetching: true,
  // The callback address carries a one-time sign-in code: keep it out of the request log and Referer.
  logging: { incomingRequests: { ignore: [/^\/oauth\/callback/] } },
  headers: async () => [
    {
      // No other website may show Nexoro inside its own page and lead a click onto "Approve".
      source: "/:path*",
      headers: [
        { key: "Content-Security-Policy", value: "frame-ancestors 'none'" },
        { key: "X-Frame-Options", value: "DENY" },
      ],
    },
    {
      source: "/oauth/callback",
      headers: [{ key: "Referrer-Policy", value: "no-referrer" }],
    },
  ],
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
