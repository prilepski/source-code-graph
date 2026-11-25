// The viewer's entry point: loads /api/meta and theme.json, builds the filter bar and the four views, routes by the URL hash.
// Deep links: #view=lineage&node=<id>&direction=in&depth=3, #view=explorer&node=<id>, #view=inspector&edge=<id>, #view=coverage.
import { createApi, ApiError } from './js/api.mjs';
import { h, clear } from './js/dom.mjs';
import { defaultFilters, defaultEvidenceClasses, withEvidenceClasses, withFirstPartyOnly, toParams, isDefault, clampConfidence } from './js/filters.mjs';
import { setupExport } from './js/components.mjs';
import { DEFAULT_CAPS } from './js/shape.mjs';
import { createExplorer } from './js/views/explorer.mjs';
import { createLineage } from './js/views/lineage.mjs';
import { createCoverage } from './js/views/coverage.mjs';
import { createInspector } from './js/views/inspector.mjs';

const VIEWS = ['explorer', 'lineage', 'coverage', 'inspector'];
const $ = (id) => document.getElementById(id);

function banner(text, { kind = 'warn', action } = {}) {
  const el = $('banner');
  clear(el);
  el.className = `banner ${kind}`;
  el.append(h('span', { text }));
  if (action) {
    const b = h('button', { type: 'button', text: action.label });
    b.addEventListener('click', action.run);
    el.append(' ', b);
  }
  el.hidden = false;
}

function fatal(e) {
  banner(e instanceof ApiError && e.kind === 'database' ? `The graph cannot be read: ${e.message}` : `The viewer cannot start: ${e.message}`, { kind: 'fatal' });
  document.documentElement.dataset.ready = 'failed';
}

function parseHash() {
  return new URLSearchParams(location.hash.replace(/^#/, ''));
}

async function main() {
  const api = createApi();
  let meta;
  try {
    meta = await api.call('meta');
  } catch (e) {
    fatal(e);
    return;
  }
  let theme;
  try {
    const r = await fetch('theme.json', { credentials: 'same-origin', cache: 'no-store' });
    if (!r.ok) throw new Error(`theme.json: ${r.status}`);
    theme = await r.json();
  } catch (e) {
    fatal(e);
    return;
  }

  let filters = defaultFilters();
  const known = new Map();
  const views = {};
  let current = 'explorer';
  const ctx = {
    api, meta, theme, known, caps: DEFAULT_CAPS,
    get filters() { return filters; },
    // An endpoint receives only the trust parameters its schema declares (the same rule the MCP tools follow).
    call(name, params = {}, opts) {
      const accepted = (meta.endpoints[name] || {}).arguments || {};
      const trust = Object.fromEntries(Object.entries(toParams(filters)).filter(([k]) => k in accepted));
      return api.call(name, { ...trust, ...params }, opts);
    },
    openEdge(id) { go('inspector', { edge: id }); },
    openLineage(id, opts = {}) { go('lineage', { node: id, ...opts }); },
    openExplorer(id) { go('explorer', { node: id }); },
    exporter: null,
  };
  ctx.exporter = setupExport($('export-dialog'), $('export-text'), $('export-title'), $('export-status'));
  $('export-close').addEventListener('click', () => ctx.exporter.close());
  $('export-copy').addEventListener('click', () => ctx.exporter.copy());
  $('export-download').addEventListener('click', () => ctx.exporter.download());
  document.addEventListener('keydown', (ev) => { if (ev.key === 'Escape') ctx.exporter.close(); });

  views.explorer = createExplorer(ctx, $('view-explorer'));
  views.lineage = createLineage(ctx, $('view-lineage'));
  views.coverage = createCoverage(ctx, $('view-coverage'));
  views.inspector = createInspector(ctx, $('view-inspector'));

  function showDb(m) {
    const d = m.database;
    $('dbinfo').textContent = `${d.nodes.toLocaleString('en-US')} nodes, ${d.edges.toLocaleString('en-US')} edges, repositories: ${(d.repos || []).join(', ') || 'none'}, database ${String(d.content_hash).slice(0, 12)}`;
  }
  showDb(meta);

  // ---- filter bar
  const bar = $('filters');
  function buildFilters() {
    clear(bar);
    const conf = h('input', { type: 'number', min: 0, max: 1, step: 0.05, value: filters.min_confidence, 'aria-label': 'Minimum confidence' });
    conf.addEventListener('change', () => { filters = { ...filters, min_confidence: clampConfidence(conf.value) }; changed(); });
    const selected = new Set(filters.evidence_classes ?? defaultEvidenceClasses(meta.evidence_classes));
    const evidence = h('span', { class: 'group' }, 'Evidence: ', meta.evidence_classes.map((c) => {
      const cb = h('input', { type: 'checkbox', checked: selected.has(c), 'aria-label': `Evidence class ${c}` });
      cb.addEventListener('change', () => {
        const next = new Set(filters.evidence_classes ?? defaultEvidenceClasses(meta.evidence_classes));
        if (cb.checked) next.add(c); else next.delete(c);
        filters = withEvidenceClasses(filters, [...next], meta.evidence_classes);
        changed();
      });
      return h('label', { class: 'check' }, cb, ` ${c}`);
    }));
    const toggle = (label, key, title) => {
      const cb = h('input', { type: 'checkbox', checked: Boolean(filters[key]) });
      cb.addEventListener('change', () => { filters = { ...filters, [key]: cb.checked }; changed(); });
      return h('label', { class: 'check', title }, cb, ` ${label}`);
    };
    const first = h('input', { type: 'checkbox', checked: Array.isArray(filters.origins) });
    first.addEventListener('change', () => { filters = withFirstPartyOnly(filters, first.checked); changed(); });
    const reset = h('button', { type: 'button', text: 'Reset to defaults' });
    reset.addEventListener('click', () => { filters = defaultFilters(); buildFilters(); changed(); });
    bar.append(h('strong', { text: 'Filters (same as the MCP tools) ' }), h('label', null, 'min confidence ', conf), evidence,
      toggle('include vendor code', 'include_vendor', 'Show nodes whose origin is vendor (third-party code)'),
      toggle('include LIKELY_* links', 'include_likely', 'Show LLM-derived or low-confidence LIKELY_* relationships (and allow llm evidence)'),
      h('label', { class: 'check', title: 'Only origin first-party: also hides generated and demo code' }, first, ' first-party only'),
      reset, h('span', { class: 'muted small', id: 'filters-state', text: isDefault(filters) ? 'defaults' : 'custom filters are active' }));
  }
  async function changed() {
    const st = $('filters-state');
    if (st) st.textContent = isDefault(filters) ? 'defaults' : 'custom filters are active';
    await views[current].refresh?.();
  }
  buildFilters();

  // ---- routing
  async function go(view, params = {}) {
    const q = new URLSearchParams({ view, ...params });
    if (location.hash.replace(/^#/, '') === q.toString()) await route();      // same link again: no hashchange event, route by hand
    else location.hash = q.toString();                                       // a new link: the hashchange event routes
  }
  async function route() {
    const p = parseHash();
    const view = VIEWS.includes(p.get('view')) ? p.get('view') : 'explorer';
    current = view;
    for (const v of VIEWS) {
      $(`view-${v}`).hidden = v !== view;
      document.querySelector(`[data-view="${v}"]`).setAttribute('aria-selected', String(v === view));
    }
    await views[view].show?.();
    if (view === 'lineage' && p.get('node')) await views.lineage.open(p.get('node'), { direction: p.get('direction'), depth: p.get('depth') });
    else if (view === 'explorer' && p.get('node')) {
      await views.explorer.focusNode(p.get('node'));
      if (p.get('expand')) await views.explorer.expand(p.get('node'));
    }
    else if (view === 'inspector' && p.get('edge')) await views.inspector.open(p.get('edge'));
    document.documentElement.dataset.view = view;
  }
  for (const b of document.querySelectorAll('[data-view]')) b.addEventListener('click', () => { location.hash = `view=${b.dataset.view}`; });
  window.addEventListener('hashchange', () => route());

  // ---- a rebuilt database is picked up without a restart: the server opens it per request; the page notices the new content hash
  setInterval(async () => {
    try {
      const m = await api.call('health');
      if (m.content_hash !== meta.database.content_hash) {
        banner('The graph database was rebuilt. ', { kind: 'warn', action: { label: 'Reload the data', run: async () => {
          meta = await api.call('meta'); ctx.meta = meta; showDb(meta); $('banner').hidden = true; buildFilters();
          for (const v of Object.values(views)) await v.refresh?.();
        } } });
      }
    } catch (e) {
      banner(e instanceof ApiError && e.kind === 'database' ? `The graph cannot be read right now: ${e.message}` : `Lost contact with the viewer server: ${e.message}`);
    }
  }, 15000);

  await route();
  document.documentElement.dataset.ready = 'true';
}

main().catch((e) => fatal(e));
