import test from 'node:test';
import assert from 'node:assert/strict';
import { GraphModel, pruneIdleMembers, layersByDepth, countsByTechnology, lineageLayout, classSafe, displayName, edgeClasses, nodeClasses,
  confidenceClass } from '../../src/legacy_graph/viewer/web/js/shape.mjs';

const N = (id, label = 'Table', extra = {}) => ({ id, label, name: id.split(':').pop(), origin: 'first-party', producer: 'p', ...extra });
const E = (edge_id, src, dst, rel = 'READS', confidence = 1) => ({ edge_id, src, dst, rel, evidence_class: 'parser', confidence, producer: 'p', file: 'f.sql', line: 3, snippet: 's' });

test('an envelope becomes nodes and edges, merged by id and edge id', () => {
  const m = new GraphModel();
  const a = m.addEnvelope({ nodes: [N('t:a'), N('t:b')], edges: [E(1, 't:a', 't:b')] });
  assert.equal(a.nodes.length, 2); assert.equal(a.edges.length, 1);
  const b = m.addEnvelope({ nodes: [N('t:a'), N('t:c')], edges: [E(1, 't:a', 't:b'), E(2, 't:c', 't:a')] });
  assert.equal(b.nodes.length, 1, 'only the new node'); assert.equal(b.edges.length, 1, 'only the new edge');
  assert.equal(m.nodes.size, 3); assert.equal(m.edges.size, 2);
});

test('the node cap refuses nodes and the edges that would need them', () => {
  const m = new GraphModel({ maxNodes: 2 });
  const r = m.addEnvelope({ nodes: [N('t:a'), N('t:b'), N('t:c')], edges: [E(1, 't:a', 't:b'), E(2, 't:a', 't:c')] });
  assert.equal(m.nodes.size, 2); assert.equal(r.refusedNodes, 1); assert.equal(r.refusedEdges, 1);
});

test('a known node keeps its truncated flag when it is updated', () => {
  const m = new GraphModel();
  m.addEnvelope({ nodes: [N('t:a')], edges: [] });
  m.markTruncated('t:a');
  m.addEnvelope({ nodes: [N('t:a', 'Table', { origin: 'vendor' })], edges: [] });
  assert.equal(m.nodes.get('t:a').truncated, true);
  assert.equal(m.nodes.get('t:a').origin, 'vendor');
});

test('elements carry classes from the label and relationship, never selectors from data', () => {
  const m = new GraphModel();
  m.addEnvelope({ nodes: [N('t:a', 'Stored Procedure"] , x'), N('t:b')], edges: [E(1, 't:a', 't:b', 'READS', 0.6)] });
  const els = m.elements();
  assert.equal(els.length, 3);
  assert.ok(els[0].classes.includes('l-Stored_Procedure___'));
  assert.ok(!/["\] ,]/.test(els[0].classes.replace(/ /g, '')));
  const edge = els.find((e) => e.group === 'edges');
  assert.equal(edge.data.source, 't:a'); assert.equal(edge.data.id, 'e1');
  assert.ok(edge.classes.includes('conf-mid'));
  assert.equal(confidenceClass(0.2), 'conf-low'); assert.equal(confidenceClass(0.9), 'conf-high'); assert.equal(confidenceClass(undefined), 'conf-unknown');
  assert.equal(classSafe('a b<c>'), 'a_b_c_');
  assert.ok(nodeClasses({ label: 'X', origin: 'vendor', role: 'start', truncated: true }).includes('truncated'));
  assert.equal(edgeClasses({ rel: 'CALLS', confidence: 1 }), 'r-CALLS conf-high');
});

test('a node with no name shows its id', () => {
  assert.equal(displayName({ id: 'x:1', name: '  ' }), 'x:1');
  assert.equal(displayName({ id: 'x:1', name: 'N' }), 'N');
});

test('members with no edges of their own are pruned from a lineage answer; busy members stay', () => {
  const env = {
    nodes: [N('t:o', 'Table', { role: 'start' }), N('c:idle', 'Column', { role: 'member' }), N('c:busy', 'Column', { role: 'member' }), N('p:reader', 'StoredProcedure')],
    edges: [E(1, 't:o', 'c:idle', 'HAS_COLUMN'), E(2, 't:o', 'c:busy', 'HAS_COLUMN'), E(3, 'p:reader', 'c:busy', 'READS')],
  };
  const out = pruneIdleMembers(env);
  assert.deepEqual(out.nodes.map((n) => n.id), ['t:o', 'c:busy', 'p:reader']);
  assert.deepEqual(out.edges.map((e) => e.edge_id), [2, 3]);
  assert.equal(out.pruned_members, 1);
  const noMembers = { nodes: [N('t:o', 'Table', { role: 'start' })], edges: [] };
  assert.equal(pruneIdleMembers(noMembers), noMembers);
});

test('lineage layers are grouped by depth in order', () => {
  const layers = layersByDepth([{ depth: 2, id: 'c' }, { depth: 0, id: 'a' }, { depth: 1, id: 'b' }, { depth: 1, id: 'b2' }]);
  assert.deepEqual(layers.map((l) => [l.depth, l.nodes.length]), [[0, 1], [1, 2], [2, 1]]);
});

test('lineage is laid out left to right with the start at the left for "what reaches it"', () => {
  assert.equal(lineageLayout('in').rankDir, 'RL');
  assert.equal(lineageLayout('out').rankDir, 'LR');
  assert.equal(lineageLayout('both').rankDir, 'LR');
  assert.equal(lineageLayout('in').name, 'dagre');
});

test('counts by technology use the theme and fall back to Other', () => {
  const theme = { nodes: { Table: { technology: 'SQL' }, Column: { technology: 'SQL' }, DotnetMethod: { technology: '.NET' } }, fallback: { node: { technology: 'Other' } } };
  const out = countsByTechnology({ Table: 5, Column: 16, DotnetMethod: 12, Mystery: 1 }, theme);
  assert.deepEqual(out.map((t) => [t.technology, t.total]), [['SQL', 21], ['.NET', 12], ['Other', 1]]);
  assert.deepEqual(out[0].labels.map((l) => l.label), ['Column', 'Table']);
});
