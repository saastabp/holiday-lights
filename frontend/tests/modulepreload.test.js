// index.html preloads every module app.js imports, so the browser fetches them all at once instead of
// finding them one round of imports at a time. This test keeps that list in step with the imports.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

const FRONTEND = new URL('../', import.meta.url);
// Written per stage by the scripts, so it may be absent from a checkout; it imports nothing.
const GENERATED_MODULES = new Set(['/js/config.js']);
const ENTRY_SCRIPT = /<script type="module" src="([^"]+)"><\/script>/;
const MODULE_PRELOAD = /<link rel="modulepreload" href="([^"]+)">/g;
// Static `import ... from '...'`, `import '...'` and `export ... from '...'`. A dynamic import() loads on
// demand and is deliberately not preloaded.
const STATIC_IMPORT = /^(?:import|export)\s+(?:[^;'"]*?\s+from\s+)?(['"])(\.{1,2}\/[^'"]+)\1/gm;

/**
 * The site path of a frontend file, such as /js/app.js.
 * @param {URL} file
 * @returns {string}
 */
function sitePath(file) {
  return `/${file.href.slice(FRONTEND.href.length)}`;
}

/**
 * Every module the entry imports, directly or through other modules, not counting the entry.
 * @param {string} entry Site path of the entry module.
 * @returns {string[]} Site paths, sorted.
 */
function importedModules(entry) {
  const seen = new Set([entry]);
  const pending = [entry];
  while (pending.length > 0) {
    const path = pending.pop();
    if (GENERATED_MODULES.has(path)) {
      continue;
    }
    const file = new URL(`.${path}`, FRONTEND);
    for (const match of readFileSync(file, 'utf8').matchAll(STATIC_IMPORT)) {
      const imported = sitePath(new URL(match[2], file));
      if (!seen.has(imported)) {
        seen.add(imported);
        pending.push(imported);
      }
    }
  }
  seen.delete(entry);
  return [...seen].sort();
}

test('index.html preloads exactly the modules app.js imports', () => {
  const html = readFileSync(new URL('index.html', FRONTEND), 'utf8');
  const entry = html.match(ENTRY_SCRIPT)?.[1];
  assert.ok(entry, 'index.html has no module script');
  const preloaded = [...html.matchAll(MODULE_PRELOAD)].map((match) => match[1]).sort();
  assert.deepEqual(preloaded, importedModules(entry));
});
