import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  /* config options here */
  cacheComponents: true,
  partialPrefetching: true,
  // The callback address carries a one-time sign-in code: keep it out of the request log and Referer.
  logging: { incomingRequests: { ignore: [/^\/oauth\/callback/] } },
  headers: async () => [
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
