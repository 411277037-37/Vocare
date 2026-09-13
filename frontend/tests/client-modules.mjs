import { readFile, access } from 'node:fs/promises';
import ts from 'typescript';
const cache = new Map();
export async function clientModuleUrl(file) {
  const path = file instanceof URL ? file : new URL(file, import.meta.url);
  if (cache.has(path.href)) return cache.get(path.href);
  const source = (await readFile(path, 'utf8')).replaceAll('import.meta.env.VITE_API_BASE_URL', 'undefined');
  let js = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext, jsx: ts.JsxEmit.ReactJSX } }).outputText;
  for (const match of [...js.matchAll(/from "([^"]+)"/g)]) {
    const name = match[1];
    let resolved;
    if (name.startsWith('.')) {
      let dependency = new URL(name + '.ts', path);
      try { await access(dependency); } catch { dependency = new URL(name + '.tsx', path); }
      resolved = await clientModuleUrl(dependency);
    } else resolved = import.meta.resolve(name);
    js = js.replaceAll(`from "${name}"`, `from ${JSON.stringify(resolved)}`);
  }
  const result = `data:text/javascript;base64,${Buffer.from(js).toString('base64')}`;
  cache.set(path.href, result);
  return result;
}
