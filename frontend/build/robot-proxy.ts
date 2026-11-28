import type { ProxyOptions } from "vite";

// This proxy exists only in Vite development, on loopback, with a bound senior.
// A production gateway must provide its own server-side device ACL and authentication.
export function robotDevProxy(target: string, backend: string, boundSeniorId: string | undefined): ProxyOptions {
  const url = new URL(target);
  if (!["http:", "https:"].includes(url.protocol) || url.username || url.password || url.search || url.hash || url.pathname !== "/") {
    throw new Error("ROBOT_API_BASE_URL must be an HTTP(S) origin without credentials");
  }
  return {
    target: url.origin, changeOrigin: true, timeout: 5000, proxyTimeout: 4500,
    rewrite: path => path.replace(/^\/robot-api/, ""),
    async bypass(req, res) {
      if (!res) return false;
      const reject = (code: number) => { res.statusCode = code; res.setHeader("Content-Type", "application/json"); res.setHeader("Cache-Control", "no-store"); res.end('{"error":"Robot data unavailable"}'); return req.url ?? "/robot-api"; };
      if (!["127.0.0.1", "::1", "::ffff:127.0.0.1"].includes(req.socket.remoteAddress ?? "")) return reject(403);
      if (req.method !== "GET" || !/^\/robot-api\/api\/(status|map|pose|scan)$/.test(req.url ?? "")) return reject(404);
      if (!boundSeniorId || !/^[1-9]\d*$/.test(boundSeniorId)) return reject(503);
      if (req.headers["x-vocare-senior-id"] !== boundSeniorId) return reject(403);
      try {
        const response = await fetch(`${backend.replace(/\/$/, "")}/api/v1/auth/me`, {
          headers: { ...(req.headers.authorization ? { Authorization: req.headers.authorization } : {}), ...(req.headers.cookie ? { Cookie: req.headers.cookie } : {}) },
          signal: AbortSignal.timeout(2000), redirect: "error", cache: "no-store",
        });
        if (!response.ok) return reject(response.status === 401 ? 401 : 403);
        const me = await response.json() as { role?: string; profile_id?: number; is_demo?: boolean };
        if (me.role !== "senior" || String(me.profile_id) !== boundSeniorId || me.is_demo !== false) return reject(403);
      } catch { return reject(503); }
      // Application credentials authorize only VoCare; never forward them over the Pi's HTTP link.
      delete req.headers.authorization; delete req.headers.cookie;
      delete req.headers["x-vocare-senior-id"]; delete req.headers["x-vocare-csrf"];
    },
    configure(proxy) {
      proxy.on("proxyRes", response => {
        response.headers["cache-control"] = "no-store";
        delete response.headers["set-cookie"];
        delete response.headers["access-control-allow-origin"];
      });
    },
  };
}
