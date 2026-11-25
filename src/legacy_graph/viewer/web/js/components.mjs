// Shared pieces of the views: node details, edge evidence, small tables, the export dialog. Text only, via the h() helper.
import { h, clear, location, formatConfidence } from './dom.mjs';
import { toDot, toMermaid } from './export.mjs';
import { describeApplied } from './filters.mjs';

export function kvTable(rows) {
  const tb = h('tbody');
  for (const [k, v] of rows) {
    if (v === null || v === undefined || v === '') continue;
    tb.append(h('tr', null, h('th', { text: k, scope: 'row' }), h('td', { text: String(v) })));
  }
  return h('table', { class: 'kv' }, tb);
}

export function dataTable(headers, rows, { empty = 'nothing to show' } = {}) {
  if (!rows.length) return h('p', { class: 'muted', text: empty });
  return h('table', { class: 'grid' }, h('thead', null, h('tr', null, headers.map((t) => h('th', { text: t })))),
    h('tbody', null, rows.map((r) => h('tr', null, r.map((c) => h('td', null, c instanceof Node ? c : String(c ?? '')))))));
}

// Both return an empty fragment (not null) when there is nothing to say, so they can be passed to append() directly.
export function notes(list) {
  return (list || []).length ? h('ul', { class: 'notes' }, list.map((t) => h('li', { text: t }))) : document.createDocumentFragment();
}

export function filtersLine(applied) {
  return applied ? h('p', { class: 'muted small', text: `Filters applied: ${describeApplied(applied)}` }) : document.createDocumentFragment();
}

// The evidence of an edge: the UI counterpart of explain_edge. `res` is an /api/explain_edge answer.
export function edgeEvidence(container, res, { onNode } = {}) {
  clear(container);
  if (!res || !(res.edges || []).length) {
    container.append(h('p', { class: 'muted', text: 'No such edge (under this database).' }), notes(res && res.query_notes));
    return;
  }
  const names = new Map((res.nodes || []).map((n) => [n.id, n]));
  const explain = new Map((res.explanations || []).map((x) => [x.edge_id, x]));
  for (const e of res.edges) {
    const x = explain.get(e.edge_id);
    const link = (id) => {
      const n = names.get(id);
      const b = h('button', { type: 'button', class: 'link', title: id, text: n ? `${n.name} (${n.label})` : id });
      if (onNode) b.addEventListener('click', () => onNode(id));
      return b;
    };
    container.append(h('section', { class: 'evidence' },
      h('h3', null, link(e.src), ' ', h('span', { class: 'rel', text: e.rel }), ' ', link(e.dst)),
      kvTable([['edge id', e.edge_id], ['evidence class', e.evidence_class], ['confidence', formatConfidence(e.confidence)], ['producer', e.producer],
               ['location', location(e.file, e.line) || 'no source location stored'], ['model', e.model], ['prompt version', e.prompt_version]]),
      e.snippet ? h('pre', { class: 'snippet', text: e.snippet }) : h('p', { class: 'muted', text: 'No snippet stored for this edge.' }),
      x ? h('p', { class: x.passes_current_filters ? 'ok' : 'warn',
                  text: x.passes_current_filters ? 'Passes the current filters.' : `Hidden by the current filters: ${x.filtered_because.join('; ')}` }) : null,
      x ? h('p', { class: 'muted small', text: x.text }) : null));
  }
  container.append(notes(res.query_notes), filtersLine(res.filters));
}

// Details of a node: get_node answer.
export function nodeDetails(container, res, { onExpand, onLineage } = {}) {
  clear(container);
  if (!res || res.status !== 'ok' || !(res.nodes || []).length) {
    container.append(h('p', { class: 'warn', text: res && res.status ? `Node: ${res.status}` : 'No details.' }), notes(res && res.query_notes));
    return;
  }
  const n = res.nodes[0];
  container.append(
    h('h3', { text: n.name }),
    h('p', { class: 'muted small', text: n.id }),
    kvTable([['label', n.label], ['origin', n.origin], ['producer', n.producer], ['repository', n.repo], ['solution', n.solution], ['project', n.project],
             ['location', location(n.file, n.line)]]),
  );
  const actions = h('div', { class: 'actions' });
  if (onExpand) { const b = h('button', { type: 'button', text: 'Expand neighbourhood' }); b.addEventListener('click', () => onExpand(n)); actions.append(b); }
  if (onLineage) { const b = h('button', { type: 'button', text: 'Show lineage' }); b.addEventListener('click', () => onLineage(n)); actions.append(b); }
  container.append(actions);
  const props = Object.entries(n.props || {});
  if (props.length) container.append(h('details', null, h('summary', { text: `Properties (${props.length})` }), kvTable(props.map(([k, v]) => [k, typeof v === 'object' ? JSON.stringify(v) : v]))));
  const nb = res.neighbours || [];
  if (nb.length) {
    container.append(h('h4', { text: 'Edges (under the current filters)' }),
      dataTable(['direction', 'relationship', 'shown', 'hidden by filters'], nb.map((r) => [r.direction, r.rel, r.count, r.hidden_by_filters])));
  }
  const un = res.unresolved_references || [];
  if (un.length) {
    container.append(h('h4', { text: 'Unresolved references' }), h('p', { class: 'muted small', text: 'Seen by the adapter, not linked to a node: absence of an edge is not absence of a dependency.' }),
      dataTable(['text', 'kind', 'location', 'producer'], un.map((u) => [u.ref_text, u.kind, location(u.file, u.line), u.producer])));
  }
  const pe = res.parse_errors || [];
  if (pe.length) container.append(h('h4', { text: 'Parse errors' }), dataTable(['line', 'message', 'producer'], pe.map((p) => [p.line, p.message, p.producer])));
  container.append(notes(res.query_notes), filtersLine(res.filters));
}

// The export dialog: DOT or Mermaid text in a read-only box, with copy and download. `getGraph` returns {nodes, edges}.
export function setupExport(dialog, textarea, titleEl, statusEl) {
  const state = { kind: 'dot', graph: null };
  const render = () => {
    const g = state.graph || { nodes: [], edges: [] };
    textarea.value = state.kind === 'dot' ? toDot(g) : toMermaid(g);
    titleEl.textContent = state.kind === 'dot' ? 'Graphviz DOT' : 'Mermaid flowchart';
    statusEl.textContent = `${g.nodes.length} nodes, ${g.edges.length} edges`;
  };
  return {
    open(kind, graph) {
      state.kind = kind;
      state.graph = graph;
      render();
      dialog.hidden = false;
      textarea.focus();
      textarea.select();
    },
    close() { dialog.hidden = true; },
    async copy() {
      try {
        await navigator.clipboard.writeText(textarea.value);
        statusEl.textContent = 'copied';
      } catch {
        textarea.select();
        statusEl.textContent = 'press Ctrl+C to copy';
      }
    },
    download() {
      const ext = state.kind === 'dot' ? 'dot' : 'mmd';
      const url = URL.createObjectURL(new Blob([textarea.value], { type: 'text/plain' }));
      const a = document.createElement('a');
      a.download = `graph.${ext}`;
      a.href = url;                                   // a blob: URL made here; never a URL from the data
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    },
  };
}
