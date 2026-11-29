import { productionApiUrl, productionFrameworkBases } from "./build/production-policy.mjs";
import vinext from "vinext";
import { defineConfig, loadEnv } from "vite";
import { robotDevProxy } from "./build/robot-proxy";
import hostingConfig from "./.openai/hosting.json";
import { sites } from "./build/sites-vite-plugin";

const SITE_CREATOR_PLACEHOLDER_DATABASE_ID =
  "00000000-0000-4000-8000-000000000000";

const { d1, r2 } = hostingConfig;

// macOS Seatbelt blocks FSEvents, so Codex previews need polling for HMR.
const isCodexSeatbeltSandbox = process.env.CODEX_SANDBOX === "seatbelt";
const backendProxyTarget =
  process.env.VOCARE_BACKEND_PROXY_TARGET ?? "http://127.0.0.1:8000";

const localBindingConfig = {
  main: "./worker/index.ts",
  compatibility_flags: ["nodejs_compat"],
  d1_databases: d1
    ? [
        {
          binding: d1,
          database_name: "site-creator-d1",
          database_id: SITE_CREATOR_PLACEHOLDER_DATABASE_ID,
        },
      ]
    : [],
  r2_buckets: r2
    ? [
        {
          binding: r2,
          bucket_name: "site-creator-r2",
        },
      ]
    : [],
};

export default defineConfig(async ({ command, mode }) => {
  const robotEnv = command === "serve" ? loadEnv(mode, process.cwd(), "ROBOT_API_") : {};
  const robotTarget = process.env.ROBOT_API_BASE_URL ?? robotEnv.ROBOT_API_BASE_URL;
  const robotSeniorId = process.env.ROBOT_API_SENIOR_ID ?? robotEnv.ROBOT_API_SENIOR_ID;
  productionApiUrl(process.env, command === "build");
  // Keep Wrangler and Miniflare state project-local. These are non-secret tool
  // settings; application environment belongs in ignored `.env*` files.
  process.env.WRANGLER_WRITE_LOGS ??= "false";
  process.env.WRANGLER_LOG_PATH ??= ".wrangler/logs";
  process.env.MINIFLARE_REGISTRY_PATH ??= ".wrangler/registry";

  // Wrangler snapshots its log path while the Cloudflare plugin is imported.
  const { cloudflare } = await import("@cloudflare/vite-plugin");

  return {
    envFile: command === "build" ? false : undefined,
    server: {
      host: "0.0.0.0",
      // IP addresses are always allowed; a named public URL (an HTTPS tunnel for Apple 健康 pairing) is added here.
      allowedHosts: ["terminal.local", "localhost", "127.0.0.1", ...(process.env.VOCARE_EXTRA_ALLOWED_HOSTS ?? "").split(",").filter(Boolean)],
      proxy: {
        ...(command === "serve" && robotTarget ? { "/robot-api": robotDevProxy(robotTarget, backendProxyTarget, robotSeniorId) } : {}),
        "/api/v1": {
          target: backendProxyTarget,
          changeOrigin: true,
        },
        "/health": {
          target: backendProxyTarget,
          changeOrigin: true,
        },
      },
      ...(isCodexSeatbeltSandbox
        ? { watch: { useFsEvents: false, usePolling: true } }
        : {}),
    },
    plugins: [
      vinext(),
      sites(),
      productionFrameworkBases(),
      cloudflare({
        viteEnvironment: { name: "rsc", childEnvironments: ["ssr"] },
        inspectorPort: false,
        config: localBindingConfig,
      }),
    ],
  };
});
