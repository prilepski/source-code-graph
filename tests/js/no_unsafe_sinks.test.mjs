// A guard on the frontend source: the repository that was read is untrusted, so nothing in our own JavaScript may turn data into markup or code.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';

const WEB = fileURLToPath(new URL('../../src/legacy_graph/viewer/web', import.meta.url));

function walk(dir) {
  return readdirSync(dir).flatMap((n) => {
    const p = join(dir, n);
    return statSync(p).isDirectory() ? (n === 'vendor' ? [] : walk(p)) : [p];
  });
}

const sources = walk(WEB).filter((p) => p.endsWith('.mjs'));
const FORBIDDEN = [
  [/\.innerHTML\b/, 'innerHTML'], [/\.outerHTML\b/, 'outerHTML'], [/insertAdjacentHTML/, 'insertAdjacentHTML'], [/document\.write/, 'document.write'],
  [/\beval\s*\(/, 'eval'], [/new\s+Function\b/, 'new Function'], [/setTimeout\s*\(\s*['"`]/, 'setTimeout with a string'], [/\.srcdoc\b/, 'srcdoc'],
  [/setAttribute\s*\(\s*['"`](on|style|href|src)/i, 'setAttribute of an event handler, style, href or src'], [/\.cssText\b/, 'cssText'],
  [/\bjQuery\b|\.html\(/, 'jQuery-style html()'], [/importScripts|new\s+Worker\b/, 'workers'], [/https?:\/\//, 'an absolute URL'],
];

test('the frontend modules exist', () => {
  assert.ok(sources.length >= 10, `found ${sources.length} modules`);
});

for (const file of sources) {
  test(`no unsafe sink in ${relative(WEB, file)}`, () => {
    const text = readFileSync(file, 'utf8').split('\n').filter((l) => !l.trim().startsWith('//')).join('\n');
    for (const [re, what] of FORBIDDEN) assert.ok(!re.test(text), `${what} is used in ${relative(WEB, file)}`);
  });
}

test('index.html has no inline script, no inline event handler, no inline style and loads only local files', () => {
  const html = readFileSync(join(WEB, 'index.html'), 'utf8');
  for (const m of html.matchAll(/<script\b([^>]*)>/gi)) assert.match(m[1], /\bsrc="[^":/]+[^":]*"/, `inline or remote script: ${m[0]}`);
  assert.ok(!/\son[a-z]+\s*=/i.test(html), 'inline event handler');
  assert.ok(!/\sstyle\s*=/i.test(html), 'inline style attribute');
  assert.ok(!/<style\b/i.test(html), 'inline style element');
  assert.ok(!/(src|href)\s*=\s*"(https?:)?\/\//i.test(html), 'remote resource');
});
