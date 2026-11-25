// A node picker: a search box that lists matching nodes (search_nodes) and calls back with the chosen one.
import { h, clear } from './dom.mjs';
import { location } from './dom.mjs';

export function createPicker(ctx, { placeholder = 'Search by name, id or part of a name', onPick, resultLimit = 25 } = {}) {
  const input = h('input', { type: 'search', placeholder, 'aria-label': 'Search nodes', autocomplete: 'off', spellcheck: 'false' });
  const button = h('button', { type: 'button', text: 'Search' });
  const label = h('label', { class: 'labelfilter' }, 'Kind ');
  const kind = h('select', { 'aria-label': 'Restrict to a node kind' }, h('option', { value: '', text: 'any' }),
    (ctx.meta.labels || []).map((l) => h('option', { value: l, text: l })));
  label.append(kind);
  const results = h('div', { class: 'results', role: 'list' });
  const root = h('div', { class: 'picker' }, h('div', { class: 'row' }, input, button), label, results);

  async function search() {
    const q = input.value.trim();
    if (!q) { clear(results); return; }
    clear(results).append(h('p', { class: 'muted', text: 'Searching...' }));
    try {
      const res = await ctx.call('search_nodes', { query: q, label: kind.value || null, limit: resultLimit });
      clear(results);
      for (const n of res.nodes) {
        const b = h('button', { type: 'button', class: 'result', role: 'listitem', title: n.id },
          h('span', { class: 'name', text: n.name }), h('span', { class: 'tag', text: n.label }), h('span', { class: 'muted small', text: location(n.file, n.line) }));
        b.addEventListener('click', () => onPick(n));
        results.append(b);
      }
      if (!res.nodes.length) results.append(h('p', { class: 'muted', text: (res.query_notes || [])[0] || 'No match.' }));
      if (res.truncated) results.append(h('p', { class: 'muted small', text: `More than ${resultLimit} matches: refine the search.` }));
    } catch (e) {
      clear(results).append(h('p', { class: 'warn', text: e.message }));
    }
  }
  button.addEventListener('click', search);
  input.addEventListener('keydown', (ev) => { if (ev.key === 'Enter') search(); });
  return { el: root, input, search, focus: () => input.focus() };
}
