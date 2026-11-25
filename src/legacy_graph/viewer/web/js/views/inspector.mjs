// Edge inspector: the evidence of one edge (the UI counterpart of explain_edge), by edge id or by source, relationship and target.
import { h, clear } from '../dom.mjs';
import { edgeEvidence } from '../components.mjs';

export function createInspector(ctx, root) {
  const id = h('input', { type: 'number', min: 1, placeholder: 'edge id', 'aria-label': 'Edge id' });
  const src = h('input', { type: 'text', placeholder: 'source (id or name)', 'aria-label': 'Source node' });
  const rel = h('input', { type: 'text', placeholder: 'relationship (optional)', 'aria-label': 'Relationship type' });
  const dst = h('input', { type: 'text', placeholder: 'target (id or name)', 'aria-label': 'Target node' });
  const byId = h('button', { type: 'button', text: 'Explain edge' });
  const byEnds = h('button', { type: 'button', text: 'Find edges between' });
  const out = h('div', { class: 'evidence-list' }, h('p', { class: 'muted', text: 'Select an edge in the Explorer or Lineage view, or enter an edge id, or the two ends of an edge.' }));
  root.append(h('div', { class: 'inspector' }, h('h2', { text: 'Edge inspector' }),
    h('p', { class: 'muted', text: 'Evidence, producer, confidence and (for LLM edges) model and prompt version, and whether the edge passes the current filters. The same answer as the explain_edge tool.' }),
    h('div', { class: 'row' }, id, byId), h('div', { class: 'row' }, src, rel, dst, byEnds), out));

  async function explain(params) {
    clear(out).append(h('p', { class: 'muted', text: 'Loading...' }));
    try {
      edgeEvidence(out, await ctx.call('explain_edge', params), { onNode: (nid) => ctx.openExplorer(nid) });
    } catch (e) {
      clear(out).append(h('p', { class: 'warn', text: e.message }));
    }
  }
  byId.addEventListener('click', () => id.value && explain({ edge_id: Number(id.value) }));
  byEnds.addEventListener('click', () => src.value && dst.value && explain({ src: src.value.trim(), dst: dst.value.trim(), rel: rel.value.trim() || null }));
  return {
    id: 'inspector',
    show() {},
    async open(edgeId) { id.value = edgeId; await explain({ edge_id: Number(edgeId) }); },
    async refresh() { if (id.value) await explain({ edge_id: Number(id.value) }); },
  };
}
