// Lineage: pick a node (table, column, procedure, iBATIS statement, page, type) and show what reaches it (callers, readers, writers) or what it reaches,
// as a left-to-right layered graph with a depth control. Arrows keep their true direction (caller or reader -> callee or table).
import { h, clear } from '../dom.mjs';
import { createCy, renderLegend, runLayout, fitView } from '../canvas.mjs';
import { createPicker } from '../picker.mjs';
import { edgeEvidence, nodeDetails, notes, filtersLine } from '../components.mjs';
import { GraphModel, lineageLayout, layersByDepth, pruneIdleMembers } from '../shape.mjs';
import { location } from '../dom.mjs';

const DIRECTIONS = [['in', 'Upstream of it: what reaches it (callers, readers, writers)'], ['out', 'What it reaches (callees, tables it reads or writes)'], ['both', 'Both directions']];

export function createLineage(ctx, root) {
  const model = new GraphModel({ maxNodes: 600 });
  let current = null;

  const canvasEl = h('div', { class: 'canvas', role: 'img', 'aria-label': 'Lineage graph' });
  const status = h('p', { class: 'status', 'aria-live': 'polite' });
  const legend = h('div', { class: 'legend' });
  const layersEl = h('div', { class: 'layers' });
  const detailsEl = h('div', { class: 'details' }, h('p', { class: 'muted', text: 'Choose a node, then select a node or an edge in the graph to see its evidence.' }));
  const picker = createPicker(ctx, { onPick: (n) => { chosen = n; targetLabel.textContent = `${n.name} (${n.label})`; targetLabel.title = n.id; run(n.id); } });
  let chosen = null;
  const targetLabel = h('p', { class: 'target muted', text: 'No node chosen yet.' });

  const direction = h('select', { 'aria-label': 'Direction' }, DIRECTIONS.map(([v, t]) => h('option', { value: v, text: t })));
  const depth = h('input', { type: 'number', min: 1, max: 12, value: 3, 'aria-label': 'Depth' });
  const members = h('input', { type: 'checkbox', checked: true, id: 'lineage-members' });
  const limit = h('input', { type: 'number', min: 10, max: 400, step: 10, value: 200, 'aria-label': 'Node cap' });
  const go = h('button', { type: 'button', text: 'Show lineage' });
  go.addEventListener('click', () => chosen && run(chosen.id));
  for (const el of [direction, depth, members]) el.addEventListener('change', () => chosen && run(chosen.id));
  const exportBtns = [['Export DOT', 'dot'], ['Export Mermaid', 'mermaid']].map(([t, k]) => {
    const b = h('button', { type: 'button', text: t }); b.addEventListener('click', () => ctx.exporter.open(k, model.snapshot())); return b;
  });

  const controls = h('div', { class: 'controls' },
    h('label', null, 'Direction ', direction), h('label', null, 'Depth ', depth),
    h('label', null, members, ' include members (columns of a table, methods of a type)'), h('label', null, 'Node cap ', limit), go, ...exportBtns);

  root.append(h('div', { class: 'lineage' },
    h('aside', { class: 'left' }, h('h2', { text: 'Start from' }), picker.el, targetLabel, h('h2', { text: 'Layers' }), layersEl),
    h('div', { class: 'center' }, controls, canvasEl, legend, status),
    h('aside', { class: 'right' }, h('h2', { text: 'Details' }), detailsEl)));

  let cyInstance = null;
  function cy() {
    if (!cyInstance) {
      cyInstance = createCy(canvasEl, ctx.theme);
      cyInstance.on('tap', 'node', (ev) => showNode(ev.target.id()));
      cyInstance.on('tap', 'edge', (ev) => showEdge(ev.target.data('edge_id')));
    }
    return cyInstance;
  }

  async function showNode(id) {
    clear(detailsEl).append(h('p', { class: 'muted', text: 'Loading...' }));
    try {
      nodeDetails(detailsEl, await ctx.call('get_node', { node: id }), { onLineage: (n) => ctx.openLineage(n.id), onExpand: (n) => ctx.openExplorer(n.id) });
    } catch (e) {
      clear(detailsEl).append(h('p', { class: 'warn', text: e.message }));
    }
  }

  async function showEdge(edgeId) {
    clear(detailsEl).append(h('p', { class: 'muted', text: 'Loading...' }));
    try {
      edgeEvidence(detailsEl, await ctx.call('explain_edge', { edge_id: edgeId }), { onNode: showNode });
    } catch (e) {
      clear(detailsEl).append(h('p', { class: 'warn', text: e.message }));
    }
  }

  function renderLayers(nodes) {
    clear(layersEl);
    for (const layer of layersByDepth(nodes)) {
      layersEl.append(h('h4', { text: layer.depth === 0 ? 'Start' : `Depth ${layer.depth}` }),
        h('ul', null, layer.nodes.map((n) => {
          const b = h('button', { type: 'button', class: 'link', title: n.id }, h('span', { text: n.name }), ' ', h('span', { class: 'tag', text: n.label }));
          b.addEventListener('click', () => { cy().elements().unselect(); cy().getElementById(n.id).select(); showNode(n.id); });
          return h('li', null, b, n.file ? h('span', { class: 'muted small', text: ` ${location(n.file, n.line)}` }) : null);
        })));
    }
  }

  async function run(nodeId) {
    current = nodeId;
    clear(status).append('Tracing...');
    try {
      const res = await ctx.call('lineage', { node: nodeId, direction: direction.value, depth: Number(depth.value) || 3, include_members: members.checked, limit: Number(limit.value) || 200 });
      if (current !== nodeId) return;                                   // a newer request replaced this one
      clear(status);
      if (res.status === 'ambiguous') {
        clear(detailsEl).append(h('p', { class: 'warn', text: `"${nodeId}" matches ${res.candidates.length} nodes; choose one:` }),
          ...res.candidates.map((c) => { const b = h('button', { type: 'button', class: 'result', title: c.id }, h('span', { class: 'name', text: c.name }), h('span', { class: 'tag', text: c.label }),
                                          h('span', { class: 'muted small', text: c.id })); b.addEventListener('click', () => { chosen = c; run(c.id); }); return b; }));
        return;
      }
      if (res.status !== 'ok') { status.append(`Cannot trace: ${res.status}`, ...(res.query_notes || []).map((t) => ` ${t}`)); return; }
      chosen = res.start;
      targetLabel.textContent = `${res.start.name} (${res.start.label})`;
      targetLabel.title = res.start.id;
      model.clear();
      const shown = pruneIdleMembers(res);
      model.addEnvelope(shown);
      const c = cy();
      c.elements().remove();
      c.add(model.elements());
      runLayout(c, lineageLayout(res.direction));
      renderLegend(legend, ctx.theme, [...model.nodes.values()].map((n) => n.label));
      renderLayers([...model.nodes.values()]);
      status.append(`${model.nodes.size} nodes, ${model.edges.size} edges; ${res.total_found} reached from ${res.start.name} to depth ${res.depth}` + (shown.pruned_members ? ` (${shown.pruned_members} member(s) with no edges of their own are not drawn)` : '') + (res.truncated ? '; TRUNCATED (a cap was reached: the graph is a lower bound)' : '') + '. ');
      status.append(h('span', { class: 'muted', text: 'Arrows point from the caller or reader to what it calls or reads.' }));
      status.append(notes(res.query_notes), filtersLine(res.filters));
      if (ctx.onLineageShown) ctx.onLineageShown(res);
    } catch (e) {
      clear(status).append(h('span', { class: 'warn', text: `Cannot trace: ${e.message}` }));
    }
  }

  return {
    id: 'lineage',
    show() { if (cyInstance) { cyInstance.resize(); fitView(cyInstance); } },
    async refresh() { if (current) await run(current); },
    async open(id, opts = {}) {
      if (opts.direction) direction.value = opts.direction;
      if (opts.depth) depth.value = opts.depth;
      picker.input.value = '';
      await run(id);
    },
    snapshot: () => model.snapshot(),
    stats: () => ({ nodes: model.nodes.size, edges: model.edges.size }),
  };
}
