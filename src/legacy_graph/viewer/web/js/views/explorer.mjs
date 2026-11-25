// Explorer: hierarchy tree synced with a canvas, search, details, double-click to expand the neighbourhood with row caps.
import { h, clear } from '../dom.mjs';
import { createCy, renderLegend, runLayout, fitView } from '../canvas.mjs';
import { createPicker } from '../picker.mjs';
import { edgeEvidence, nodeDetails, notes } from '../components.mjs';
import { GraphModel, neighbourhoodLayout, nodeClasses, edgeClasses, DEFAULT_CAPS } from '../shape.mjs';

export function createExplorer(ctx, root) {
  const model = new GraphModel({ maxNodes: DEFAULT_CAPS.maxNodes });
  const paging = new Map();                      // node id -> { cursor, done } for repeated expansion
  const treeRows = new Map();                    // node id -> row element (tree/canvas sync)

  const treeEl = h('div', { class: 'tree', role: 'tree', 'aria-label': 'Repository hierarchy' });
  const canvasEl = h('div', { class: 'canvas', role: 'img', 'aria-label': 'Graph canvas' });
  const status = h('p', { class: 'status', 'aria-live': 'polite' });
  const legend = h('div', { class: 'legend' });
  const detailsEl = h('div', { class: 'details' }, h('p', { class: 'muted', text: 'Select a node or an edge on the canvas, or search for one.' }));
  const picker = createPicker(ctx, { onPick: (n) => addNodes([n], { select: true }) });

  const btn = (text, title, fn) => { const b = h('button', { type: 'button', title, text }); b.addEventListener('click', fn); return b; };
  const toolbar = h('div', { class: 'toolbar' },
    btn('Fit', 'Fit the graph to the canvas', () => fitView(cy())),
    btn('Re-layout', 'Run the force-directed layout again', () => layout(true)),
    btn('Collapse groups', 'Collapse compound nodes (a node whose children were added as a group)', () => groupApi()?.collapseAll()),
    btn('Expand groups', 'Expand collapsed compound nodes', () => groupApi()?.expandAll()),
    btn('Clear', 'Remove everything from the canvas', clearAll),
    btn('Export DOT', 'Export the graph on the canvas as Graphviz DOT', () => ctx.exporter.open('dot', model.snapshot())),
    btn('Export Mermaid', 'Export the graph on the canvas as a Mermaid flowchart', () => ctx.exporter.open('mermaid', model.snapshot())));

  root.append(h('div', { class: 'explorer' },
    h('aside', { class: 'left' }, h('h2', { text: 'Find' }), picker.el, h('h2', { text: 'Hierarchy' }), treeEl),
    h('div', { class: 'center' }, toolbar, canvasEl, legend, status),
    h('aside', { class: 'right' }, h('h2', { text: 'Details' }), detailsEl)));

  let cyInstance = null;
  function cy() {
    if (!cyInstance) {
      cyInstance = createCy(canvasEl, ctx.theme);
      cyInstance.on('tap', 'node', (ev) => selectNode(ev.target.id()));
      cyInstance.on('dbltap', 'node', (ev) => expand(ev.target.id()));
      cyInstance.on('tap', 'edge', (ev) => showEdge(ev.target.data('edge_id')));
      try { cyInstance.expandCollapse({ layoutBy: { name: 'fcose', animate: false, randomize: false, fit: false }, fisheye: false, animate: false, undoable: false, cueEnabled: true }); } catch (e) { console.warn('expand-collapse unavailable', e); } // eslint-disable-line no-console
    }
    return cyInstance;
  }
  const groupApi = () => (typeof cy().expandCollapse === 'function' ? cy().expandCollapse('get') : null);

  function say(text, extra) {
    clear(status).append(text, extra || '');
  }

  function summary(extraNote) {
    const t = [...model.nodes.values()].filter((n) => n.truncated).length;
    say(`${model.nodes.size} nodes, ${model.edges.size} edges on the canvas` + (t ? `; ${t} node(s) have more edges than shown (dashed outline: double-click for the next page)` : '') + (extraNote ? `; ${extraNote}` : '') +
        `. Cap: ${model.caps.maxNodes} nodes.`);
    renderLegend(legend, ctx.theme, [...model.nodes.values()].map((n) => n.label));
  }

  function draw(added, { anchor, fit = false, relayout = true } = {}) {
    const c = cy();
    const withParents = (els) => [...els.filter((e) => !e.data.parent), ...els.filter((e) => e.data.parent)];
    const nodeEls = withParents(added.nodes.map((d) => ({ group: 'nodes', data: { ...d }, classes: nodeClasses(d) })));
    const ap = anchor && c.getElementById(anchor).length ? c.getElementById(anchor).position() : { x: c.width() / 2, y: c.height() / 2 };
    nodeEls.forEach((e, i) => { e.position = { x: ap.x + 60 * Math.cos(i) + 5 * i, y: ap.y + 60 * Math.sin(i) + 5 * i }; });
    c.add(nodeEls);
    c.add(added.edges.map((d) => ({ group: 'edges', data: { ...d }, classes: edgeClasses(d) })));
    if (relayout && added.nodes.length) layout(fit);
  }

  function layout(fit) {
    runLayout(cy(), { ...neighbourhoodLayout(false), fit });
  }

  async function addNodes(nodes, { select = false, parent = null } = {}) {
    const extra = parent ? () => ({ parent }) : () => ({});
    const env = { nodes: nodes.slice(), edges: [] };
    if (parent && !model.nodes.has(parent)) {
      const p = ctx.known.get(parent);
      if (p) env.nodes.unshift(p);
    }
    const added = model.addEnvelope(env, { extra });
    for (const n of added.nodes) ctx.known.set(n.id, n);
    draw(added, { fit: model.nodes.size === added.nodes.length });
    summary(added.refusedNodes ? `${added.refusedNodes} node(s) not added: the canvas cap was reached` : '');
    if (select && nodes[0]) selectNode(nodes[0].id);
  }

  async function selectNode(id) {
    const c = cy();
    c.elements().unselect();
    const el = c.getElementById(id);
    if (el.length) el.select();
    for (const [k, line] of treeRows) {
      if (k === id) line.setAttribute('aria-current', 'true'); else line.removeAttribute('aria-current');
    }
    clear(detailsEl).append(h('p', { class: 'muted', text: 'Loading...' }));
    try {
      const res = await ctx.call('get_node', { node: id });
      nodeDetails(detailsEl, res, { onExpand: (n) => expand(n.id), onLineage: (n) => ctx.openLineage(n.id) });
    } catch (e) {
      clear(detailsEl).append(h('p', { class: 'warn', text: e.message }));
    }
  }

  async function showEdge(edgeId) {
    cy().nodes().unselect();
    clear(detailsEl).append(h('p', { class: 'muted', text: 'Loading...' }));
    try {
      const res = await ctx.call('explain_edge', { edge_id: edgeId });
      edgeEvidence(detailsEl, res, { onNode: selectNode });
      detailsEl.prepend(h('p', { class: 'actions' }, btn('Open in the edge inspector', '', () => ctx.openEdge(edgeId))));
    } catch (e) {
      clear(detailsEl).append(h('p', { class: 'warn', text: e.message }));
    }
  }

  async function expand(id) {
    const st = paging.get(id) || { cursor: null, done: false };
    if (st.done) { summary(`all edges of this node are shown`); return; }
    say('Expanding...');
    try {
      if (!model.nodes.has(id)) await addNodes([ctx.known.get(id)].filter(Boolean));
      const res = await ctx.call('neighbors', { node: id, direction: 'both', limit: ctx.caps.expandRows, cursor: st.cursor });
      if (res.status !== 'ok') { say(`Cannot expand: ${res.status}`); return; }
      for (const n of res.nodes) ctx.known.set(n.id, n);
      const added = model.addEnvelope(res);
      const more = Boolean(res.truncated && res.next_cursor);
      paging.set(id, { cursor: res.next_cursor, done: !more });
      model.markTruncated(id, more);
      draw(added, { anchor: id });
      const el = cy().getElementById(id);
      if (el.length) { el.toggleClass('truncated', more); }
      const total = res.total_edges ?? '?';
      summary(`${res.nodes.length - 1} neighbour node(s) for ${model.nodes.get(id)?.name ?? id}` + (more ? ` (first ${ctx.caps.expandRows} of ${total} edges; double-click again for more)` : ` (${total} edges)`) +
              (added.refusedNodes ? `; ${added.refusedNodes} not added: canvas cap` : ''));
      detailsEl.append(notes(res.query_notes));
    } catch (e) {
      say(`Cannot expand: ${e.message}`);
    }
  }

  function clearAll() {
    cy().elements().remove();
    model.clear();
    paging.clear();
    summary();
  }

  // ---- tree
  function row(n) {
    const li = h('li', { role: 'treeitem', 'aria-expanded': n.has_children ? 'false' : null });
    const line = h('div', { class: 'row' });
    const kids = h('ul', { role: 'group', hidden: true });
    let loaded = false;
    const toggle = h('button', { type: 'button', class: 'toggle', 'aria-label': `Expand ${n.name}`, text: n.has_children ? '+' : '' });
    if (!n.has_children) toggle.disabled = true;
    const name = h('button', { type: 'button', class: 'node', title: n.id }, h('span', { class: 'name', text: n.name }), h('span', { class: 'tag', text: n.label }));
    name.addEventListener('click', () => { ctx.known.set(n.id, n); if (!model.nodes.has(n.id)) addNodes([n], { select: true }); else selectNode(n.id); });
    line.append(toggle, name);
    if (n.has_children) {
      line.append(btn('group', 'Add the children to the canvas as a group (a compound node)', async () => {
        const res = await ctx.call('hierarchy', { parent: n.id, limit: 60 });
        for (const k of res.nodes) ctx.known.set(k.id, k);
        ctx.known.set(n.id, n);
        await addNodes(res.nodes, { parent: n.id });
        if (res.truncated) say(`${res.nodes.length} children added; the group is capped (more exist: use the tree)`);
      }));
    }
    toggle.addEventListener('click', async () => {
      const open = li.getAttribute('aria-expanded') === 'true';
      li.setAttribute('aria-expanded', String(!open));
      toggle.textContent = open ? '+' : '-';
      kids.hidden = open;
      if (!open && !loaded) { loaded = true; await loadChildren(n.id, kids); }
    });
    treeRows.set(n.id, line);
    li.append(line, kids);
    return li;
  }

  async function loadChildren(parent, ul, cursor = null) {
    const more = ul.querySelector(':scope > li.more');
    more?.remove();
    try {
      const res = await ctx.call('hierarchy', { parent, limit: 100, cursor });
      for (const n of res.nodes) { ctx.known.set(n.id, n); ul.append(row(n)); }
      if (!res.nodes.length && !cursor) ul.append(h('li', { class: 'muted small', text: (res.query_notes || ['nothing below this node'])[0] }));
      if (res.truncated && res.next_cursor) {
        const li = h('li', { class: 'more' });
        li.append(btn('more...', 'Load the next page of children', () => loadChildren(parent, ul, res.next_cursor)));
        ul.append(li);
      }
    } catch (e) {
      ul.append(h('li', { class: 'warn', text: e.message }));
    }
  }

  async function loadRoots() {
    clear(treeEl);
    treeRows.clear();
    const ul = h('ul', { role: 'group' });
    treeEl.append(ul);
    await loadChildren(null, ul);
  }

  return {
    id: 'explorer',
    async show() { cyInstance?.resize(); if (!treeEl.firstChild) await loadRoots(); else if (cyInstance) fitView(cyInstance); },
    async refresh() { await loadRoots(); },
    async focusNode(id) {
      const res = await ctx.call('resolve_name', { name: id });
      if (res.status === 'ok' && res.node) await addNodes([res.node], { select: true });
      else say(res.status === 'ambiguous' ? `${id} is ambiguous (${res.candidates.length} candidates): search for it and pick one` : `${id}: ${res.status}`);
    },
    expand,
    clear: clearAll,
    snapshot: () => model.snapshot(),
    // For smoke tests: what is on the canvas.
    stats: () => ({ nodes: model.nodes.size, edges: model.edges.size }),
  };
}
