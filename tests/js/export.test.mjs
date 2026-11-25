import test from 'node:test';
import assert from 'node:assert/strict';
import { dotQuote, toDot, toMermaid, mermaidText } from '../../src/legacy_graph/viewer/web/js/export.mjs';

const nasty = 'a"b\\c\nd]e|f<img src=x onerror=alert(1)>`g#h&i';
const graph = {
  nodes: [{ id: 'x:1', name: 'Orders', label: 'Table' }, { id: 'x:2"; evil [', name: nasty, label: 'Dotnet\nMethod' }],
  edges: [{ source: 'x:2"; evil [', target: 'x:1', rel: 'READS' }, { source: 'x:1', target: 'x:2"; evil [', rel: 'LIKELY_CALLS' }, { source: 'x:1', target: 'missing', rel: 'READS' }],
};

test('DOT: quotes and backslashes are escaped, newlines cannot end a statement', () => {
  const q = dotQuote(nasty);
  assert.ok(q.startsWith('"') && q.endsWith('"'));
  const inner = q.slice(1, -1);
  assert.ok(!/(^|[^\\])"/.test(inner.replace(/\\\\/g, '')), 'every inner quote is escaped');
  assert.ok(!inner.includes('\n'));
  const dot = toDot(graph);
  assert.match(dot, /^digraph "legacy_graph" \{/);
  assert.equal(dot.trim().split('\n').at(-1), '}');
  for (const line of dot.split('\n').slice(4, -2)) assert.match(line, /^ {2}"([^"\\]|\\.)*"( -> "([^"\\]|\\.)*")? \[label=.*\];$/, line);
  assert.ok(dot.includes('style=dashed'), 'LIKELY_* edges are dashed');
});

test('DOT: control characters and line separators are removed', () => {
  assert.equal(dotQuote('a\u0000b c\r\nd'), '"a b c d"');
});

test('Mermaid: ids are synthetic and text cannot carry markup or break the label', () => {
  const m = toMermaid(graph);
  const lines = m.trim().split('\n');
  assert.equal(lines[0], 'flowchart LR');
  assert.equal(lines.filter((l) => l.startsWith('  n') && l.includes('["')).length, 2);
  for (const l of lines.slice(1)) {
    assert.ok(!l.includes('<img'), l);
    if (l.includes('["')) assert.ok(!/[<>`\\]/.test(l.replace(/<br\/>/g, '')), l);
  }
  const labelLine = lines.find((l) => l.includes('#lt;img'));
  assert.ok(labelLine, 'the markup characters became entity codes');
  assert.equal((labelLine.match(/"/g) || []).length, 2, 'only the two quotes that delimit the label');
  assert.equal(lines.filter((l) => l.includes('-->')).length, 2, 'an edge to a node that is not in the graph is not exported');
});

test('Mermaid text escapes # first so an entity-looking input stays text', () => {
  assert.equal(mermaidText('#lt;'), '#35;lt;');
  assert.equal(mermaidText('a|b'), 'a#124;b');
});
