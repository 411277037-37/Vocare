import { readdir, readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { productionApiUrl } from '../build/production-policy.mjs';

export async function checkArtifact(root, environment = process.env) {
  const api = productionApiUrl(environment, true);
  const forbidden = /localhost|127\.0\.0\.1|OPENAI_API_KEY|JWT_SECRET|SMTP_PASSWORD|DATABASE_URL|METRICS_TOKEN|SENTRY_DSN|ERROR_TRACKING_DSN/i;
  const secretValues = Object.entries(environment).filter(([k,v]) => /SECRET|PASSWORD|API_KEY|METRICS_TOKEN|DATABASE_URL|DSN/.test(k) && v && v.length >= 8).map(([,v])=>v);
  let publicApiFound = false;
  async function visit(dir) {
    for (const item of await readdir(dir, { withFileTypes: true })) {
      const path = resolve(dir, item.name);
      if (item.isSymbolicLink()) throw new Error('Artifact symlink rejected');
      if (item.isDirectory()) { await visit(path); continue; }
      if (!/\.(js|json|html|css|map|txt)$/.test(item.name)) continue;
      const content = await readFile(path, 'utf8');
      if (forbidden.test(content) || secretValues.some(value => content.includes(value))) throw new Error('Unsafe production artifact: ' + item.name);
      publicApiFound ||= content.includes(api);
    }
  }
  await visit(root);
  if (!publicApiFound) throw new Error('Production API URL missing from artifact');
}
if (process.argv[1] && resolve(process.argv[1]) === new URL(import.meta.url).pathname) {
  await checkArtifact(resolve('dist'));
  console.log('Production artifact: no loopback URLs or secret identifiers/values; public API present.');
}
