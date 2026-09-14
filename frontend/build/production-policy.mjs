import { readFile, writeFile } from "node:fs/promises";
import { resolve } from "node:path";

// Only explicitly public configuration is permitted in browser substitution.
export function productionApiUrl(environment, production) {
  for (const key of Object.keys(environment)) {
    if (/^(VITE_|NEXT_PUBLIC_)/.test(key) && /(SECRET|TOKEN|PASSWORD|DATABASE|DSN|API_KEY)/i.test(key)) {
      throw new Error(`Forbidden public configuration: ${key}`);
    }
  }
  if (!production) return environment.VITE_API_BASE_URL || '/api/v1';
  let url;
  try { url = new URL(environment.VITE_API_BASE_URL); } catch { throw new Error('VITE_API_BASE_URL is required for production'); }
  if (url.protocol !== 'https:' || !url.hostname.includes('.') || /localhost|127\.|^\[|\.test$|\.invalid$/i.test(url.hostname) || url.username || url.password || url.search || url.hash || url.pathname !== '/api/v1') {
    throw new Error('VITE_API_BASE_URL must be a public HTTPS /api/v1 URL');
  }
  return url.href;
}

// Vinext 0.0.50 uses these literals ONLY as inert URL parsing/cache bases,
// or in its development-origin allowlist. Never rewrite application API URLs.
export function productionFrameworkBases() {
  let root;
  return {
    name: 'vocare-production-framework-bases', apply: 'build',
    configResolved(config) { root = config.root; },
    closeBundle: {
      order: 'post', sequential: true,
      async handler() {
        const path = resolve(root, 'dist/server/wrangler.json');
        let text;
        try { text = await readFile(path, 'utf8'); }
        catch (error) { if (error.code === 'ENOENT') return; throw error; }
        const config = JSON.parse(text);
        // Emitted Wrangler dev-server defaults are not production settings.
        delete config.dev;
        await writeFile(path, JSON.stringify(config));
      },
    },
    transform(code, id) {
      if (!id.includes('/node_modules/vinext/') && !id.replaceAll('\0', '').startsWith('virtual:vinext-')) return null;
      return { code: code
        .replaceAll('"https://localhost"', '"https://url-base.invalid"')
        .replaceAll('"http://localhost"', '"https://url-base.invalid"')
        .replaceAll('"localhost:3000"', '"url-base.invalid"')
        .replace(/(?:const|var) __safeDevHosts = \[[\s\S]*?\];/, 'const __safeDevHosts = [];')
        .replaceAll('originHostname.endsWith(".localhost")', 'false'), map: null };
    },
  };
}
