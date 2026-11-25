// Cytoscape setup shared by the Explorer and the Lineage view. The vendored libraries are classic scripts that define globals
// (cytoscape, cytoscapeDagre, cytoscapeFcose, cytoscapeExpandCollapse); the extensions are registered once.
import { cyStyle, legendEntries } from './theme.mjs';
import { h, clear } from './dom.mjs';

let registered = false;

function isRegistered(cytoscape, type, name) {
  try { return !!cytoscape(type, name); } catch { return false; }
}

export function registerExtensions() {
  if (registered) return;
  const cytoscape = globalThis.cytoscape;
  if (typeof cytoscape !== 'function') throw new Error('the Cytoscape library did not load (vendor/cytoscape.min.js)');
  for (const [type, name, global] of [['layout', 'dagre', 'cytoscapeDagre'], ['layout', 'fcose', 'cytoscapeFcose'], ['core', 'expandCollapse', 'cytoscapeExpandCollapse']]) {
    if (!isRegistered(cytoscape, type, name) && typeof globalThis[global] === 'function') cytoscape.use(globalThis[global]);
  }
  registered = true;
}

export function prefersDark() {
  return !!(globalThis.matchMedia && globalThis.matchMedia('(prefers-color-scheme: dark)').matches);
}

export function createCy(container, theme) {
  registerExtensions();
  return globalThis.cytoscape({ container, elements: [], style: cyStyle(theme, { dark: prefersDark() }), minZoom: 0.05, maxZoom: 4,
                                boxSelectionEnabled: false, selectionType: 'single' });
}

export function renderLegend(container, theme, labels) {
  clear(container);
  for (const e of legendEntries(theme, labels)) {
    const sw = h('span', { class: 'swatch' });
    sw.style.backgroundColor = e.color;              // a colour from theme.json (generated from the schema), set through the CSSOM
    container.append(h('span', { class: 'legend-item', title: e.technology }, sw, e.label));
  }
}

// Fit everything in view, but never zoom in beyond 1.3 (a single node would otherwise fill the canvas).
export function fitView(cy, padding = 30) {
  cy.fit(undefined, padding);
  if (cy.zoom() > 1.3) { cy.zoom(1.3); cy.center(); }
}

// Run a layout and fit the result. Layout failures (a degenerate graph) must not break the page.
export function runLayout(cy, options) {
  if (cy.nodes().length === 0) return;
  try {
    const fit = options.fit !== false;
    const l = cy.layout({ ...options, fit: false });
    l.run();
    if (fit) fitView(cy, options.padding ?? 30);
  } catch (e) {
    console.error('layout failed', e);                // eslint-disable-line no-console
  }
}
