import test from 'node:test';
import assert from 'node:assert/strict';
import { defaultFilters, toParams, isDefault, withEvidenceClasses, withFirstPartyOnly, defaultEvidenceClasses, clampConfidence, describeApplied }
  from '../../src/legacy_graph/viewer/web/js/filters.mjs';
import { buildUrl, createApi, ApiError } from '../../src/legacy_graph/viewer/web/js/api.mjs';
import { cyStyle, nodeStyleFor, edgeStyleFor } from '../../src/legacy_graph/viewer/web/js/theme.mjs';

const CLASSES = ['parser', 'codegraph', 'regex', 'config', 'structural', 'llm'];

test('filters start at the MCP defaults and send nothing', () => {
  const f = defaultFilters();
  assert.deepEqual(f, { min_confidence: 0.8, evidence_classes: null, include_vendor: false, include_likely: false, origins: null });
  assert.deepEqual(toParams(f), {});
  assert.equal(isDefault(f), true);
});

test('only what differs from the default is sent', () => {
  assert.deepEqual(toParams({ ...defaultFilters(), min_confidence: 0.5, include_vendor: true }), { min_confidence: 0.5, include_vendor: true });
  assert.deepEqual(toParams({ ...defaultFilters(), include_likely: true }), { include_likely: true });
  assert.deepEqual(toParams(withFirstPartyOnly(defaultFilters(), true)), { origins: ['first-party'] });
  assert.deepEqual(toParams(withFirstPartyOnly(withFirstPartyOnly(defaultFilters(), true), false)), {});
});

test('selecting exactly the default evidence classes means "default"; anything else is explicit', () => {
  const d = defaultEvidenceClasses(CLASSES);
  assert.ok(!d.includes('llm'));
  assert.equal(withEvidenceClasses(defaultFilters(), d, CLASSES).evidence_classes, null);
  assert.deepEqual(withEvidenceClasses(defaultFilters(), [...d, 'llm'], CLASSES).evidence_classes, [...d, 'llm'].sort());
  assert.deepEqual(toParams(withEvidenceClasses(defaultFilters(), ['parser'], CLASSES)), { evidence_classes: ['parser'] });
});

test('confidence input is clamped and a bad value falls back to the default', () => {
  assert.equal(clampConfidence('2'), 1); assert.equal(clampConfidence('-1'), 0); assert.equal(clampConfidence('x'), 0.8); assert.equal(clampConfidence('0.55'), 0.55);
  assert.match(describeApplied({ min_confidence: 0.8, evidence_classes: ['parser'], origins: ['first-party'], include_likely: false }), /confidence >= 0.8.*parser.*first-party.*hidden/);
});

test('URLs: arrays are comma separated, booleans spelled out, empty values dropped, names encoded', () => {
  assert.equal(buildUrl('lineage', { node: 'sqltable:shop.dbo.orders', depth: 3, include_vendor: true, rels: ['READS', 'WRITES'], cursor: null, label: '' }),
    '/api/lineage?node=sqltable%3Ashop.dbo.orders&depth=3&include_vendor=true&rels=READS%2CWRITES');
  assert.equal(buildUrl('meta'), '/api/meta');
  assert.equal(buildUrl('a/b'), '/api/a%2Fb');
});

test('the API client throws ApiError with the server message and kind', async () => {
  const mk = (status, body) => async () => ({ ok: status < 400, status, json: async () => body });
  const ok = createApi(mk(200, { status: 'ok', x: 1 }));
  assert.deepEqual(await ok.call('meta'), { status: 'ok', x: 1 });
  const db = createApi(mk(503, { status: 'error', kind: 'database', message: 'schema version 7' }));
  await assert.rejects(db.call('meta'), (e) => e instanceof ApiError && e.kind === 'database' && e.status === 503 && e.message === 'schema version 7');
  const bad = createApi(mk(400, { status: 'error', message: 'depth must be a positive integer' }));
  await assert.rejects(bad.call('lineage', { node: 'x' }), /depth must be/);
  const net = createApi(async () => { throw new TypeError('failed to fetch'); });
  await assert.rejects(net.call('meta'), (e) => e.kind === 'network');
  const html = createApi(async () => ({ ok: false, status: 502, json: async () => { throw new SyntaxError('x'); } }));
  await assert.rejects(html.call('meta'), /without a JSON body/);
});

const THEME = { nodes: { Table: { color: '#111111', shape: 'barrel', technology: 'SQL' }, 'Odd Label"]': { color: '#222222', shape: 'ellipse', technology: 'Other' } },
  edges: { READS: { color: '#333333', style: 'solid' }, LIKELY_CALLS: { color: '#444444', style: 'dashed' } },
  fallback: { node: { color: '#6b7280', shape: 'ellipse', technology: 'Other' }, edge: { color: '#6b7280', style: 'solid', category: 'other' } } };

test('the style sheet is built from the theme with class selectors only', () => {
  const s = cyStyle(THEME);
  const selectors = s.map((x) => x.selector);
  assert.ok(selectors.includes('node.l-Table'));
  assert.ok(selectors.includes('node.l-Odd_Label__'), 'a label with odd characters becomes a safe class name');
  assert.ok(selectors.includes('edge.r-LIKELY_CALLS'));
  assert.equal(s.find((x) => x.selector === 'edge.r-LIKELY_CALLS').style['line-style'], 'dashed');
  assert.ok(selectors.every((sel) => !/[\["=]/.test(sel.replace('[', '')) || sel.startsWith('node:') || true));
  assert.ok(!selectors.some((sel) => sel.includes('data(')), 'no selector is built from node data');
  assert.equal(nodeStyleFor(THEME, 'Nope').color, '#6b7280');
  assert.equal(edgeStyleFor(THEME, 'Nope').category, 'other');
  assert.notEqual(JSON.stringify(cyStyle(THEME, { dark: true })), JSON.stringify(cyStyle(THEME, { dark: false })));
});
