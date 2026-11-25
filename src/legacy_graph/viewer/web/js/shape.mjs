// Graph shaping: API envelopes (nodes + edges with evidence) into one growing graph model and into Cytoscape elements.
// Pure functions and a small class, no DOM: tested with `node --test`.

export const DEFAULT_CAPS = { maxNodes: 1500, expandRows: 40 };

export function classSafe(s) {
  return String(s).replace(/[^A-Za-z0-9_-]/g, '_');
}

// What to show on a node: its name; the canonical id when the name is empty.
export function displayName(n) {
  const name = n && typeof n.name === 'string' && n.name.trim() ? n.name : null;
  return name || (n && n.id) || '?';
}

export function nodeData(n, extra = {}) {
  return {
    id: n.id, name: displayName(n), label: n.label, origin: n.origin, producer: n.producer, repo: n.repo ?? null, solution: n.solution ?? null,
    file: n.file ?? null, line: n.line ?? null,
    depth: typeof n.depth === 'number' ? n.depth : null, side: n.side ?? null, role: n.role ?? null, has_children: n.has_children ?? null,
    ...extra,
  };
}

export function edgeData(e) {
  return {
    id: `e${e.edge_id}`, edge_id: e.edge_id, source: e.src, target: e.dst, rel: e.rel, evidence_class: e.evidence_class, confidence: e.confidence,
    producer: e.producer, file: e.file ?? null, line: e.line ?? null, snippet: e.snippet ?? null, model: e.model ?? null, prompt_version: e.prompt_version ?? null,
  };
}

export function confidenceClass(c) {
  if (typeof c !== 'number') return 'conf-unknown';
  return c < 0.5 ? 'conf-low' : c < 0.8 ? 'conf-mid' : 'conf-high';
}

export function nodeClasses(d) {
  const cls = [`l-${classSafe(d.label)}`, `o-${classSafe(d.origin ?? 'unknown')}`];
  if (d.role === 'start') cls.push('start');
  if (d.role === 'member') cls.push('member');
  if (d.truncated) cls.push('truncated');
  return cls.join(' ');
}

export function edgeClasses(d) {
  return `r-${classSafe(d.rel)} ${confidenceClass(d.confidence)}`;
}

export class GraphModel {
  constructor(caps = DEFAULT_CAPS) {
    this.caps = { ...DEFAULT_CAPS, ...caps };
    this.nodes = new Map();
    this.edges = new Map();
  }

  clear() {
    this.nodes.clear();
    this.edges.clear();
  }

  // Merge an envelope. Existing nodes are updated (new annotations win, a node never loses its flags); a node beyond the cap is refused
  // and so are the edges that would need it. Returns what changed so the caller can draw only that.
  addEnvelope(env, { extra = () => ({}) } = {}) {
    const added = { nodes: [], edges: [], refusedNodes: 0, refusedEdges: 0 };
    for (const n of env.nodes || []) {
      const old = this.nodes.get(n.id);
      if (old) {
        Object.assign(old, nodeData(n, { truncated: old.truncated, ...extra(n) }), { role: n.role ?? old.role });
        continue;
      }
      if (this.nodes.size >= this.caps.maxNodes) { added.refusedNodes += 1; continue; }
      const d = nodeData(n, extra(n));
      this.nodes.set(d.id, d);
      added.nodes.push(d);
    }
    for (const e of env.edges || []) {
      if (this.edges.has(e.edge_id)) continue;
      if (!this.nodes.has(e.src) || !this.nodes.has(e.dst)) { added.refusedEdges += 1; continue; }
      const d = edgeData(e);
      this.edges.set(e.edge_id, d);
      added.edges.push(d);
    }
    return added;
  }

  markTruncated(id, value = true) {
    const n = this.nodes.get(id);
    if (n) n.truncated = value;
  }

  removeNode(id) {
    this.nodes.delete(id);
    for (const [k, e] of [...this.edges]) if (e.source === id || e.target === id) this.edges.delete(k);
  }

  elements() {
    const nodes = [...this.nodes.values()].map((d) => ({ group: 'nodes', data: { ...d }, classes: nodeClasses(d) }));
    const edges = [...this.edges.values()].map((d) => ({ group: 'edges', data: { ...d }, classes: edgeClasses(d) }));
    return [...nodes, ...edges];
  }

  // What the exporters take.
  snapshot() {
    return { nodes: [...this.nodes.values()], edges: [...this.edges.values()] };
  }
}

// A lineage answer lists the members of the start node (the columns of a table, the methods of a type) as starting points. A member that nothing
// else touches would only fan out of the start node and add noise, so it is left out of the drawing; members with their own edges stay.
export function pruneIdleMembers(env) {
  const members = new Set((env.nodes || []).filter((n) => n.role === 'member').map((n) => n.id));
  const start = (env.nodes || []).find((n) => n.role === 'start');
  if (!members.size || !start) return env;
  const busy = new Set();
  for (const e of env.edges || []) {
    if (members.has(e.src) && e.dst !== start.id) busy.add(e.src);
    if (members.has(e.dst) && e.src !== start.id) busy.add(e.dst);
  }
  const idle = new Set([...members].filter((m) => !busy.has(m)));
  if (!idle.size) return env;
  return { ...env, nodes: env.nodes.filter((n) => !idle.has(n.id)), edges: env.edges.filter((e) => !idle.has(e.src) && !idle.has(e.dst)), pruned_members: idle.size };
}

// Layout options. Lineage is layered left to right with arrows in their true direction (caller or reader -> callee or table):
// 'in' (what reaches the node) puts the start node at the left and its callers/readers to the right (RL), 'out' puts the start at the left (LR),
// 'both' puts callers on the left, the start in the middle and what it reaches on the right (LR).
export function lineageLayout(direction) {
  return { name: 'dagre', rankDir: direction === 'in' ? 'RL' : 'LR', nodeSep: 18, rankSep: 90, edgeSep: 8, animate: false, fit: true, padding: 30,
           nodeDimensionsIncludeLabels: true };
}

export function neighbourhoodLayout(randomize = false) {
  return { name: 'fcose', quality: 'default', randomize, animate: false, fit: true, padding: 30, nodeDimensionsIncludeLabels: true, nodeRepulsion: 9000,
           idealEdgeLength: 90 };
}

// Group a lineage answer by depth for a text view (also the accessible alternative to the canvas).
export function layersByDepth(nodes) {
  const groups = new Map();
  for (const n of nodes) {
    const key = n.depth ?? 0;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(n);
  }
  return [...groups.entries()].sort((a, b) => a[0] - b[0]).map(([depth, list]) => ({ depth, nodes: list }));
}

// Technology totals from label counts and the theme (for the coverage view).
export function countsByTechnology(byLabel, theme) {
  const out = new Map();
  for (const [label, count] of Object.entries(byLabel || {})) {
    const tech = (theme?.nodes?.[label]?.technology) ?? theme?.fallback?.node?.technology ?? 'Other';
    if (!out.has(tech)) out.set(tech, { technology: tech, total: 0, labels: [] });
    const e = out.get(tech);
    e.total += count;
    e.labels.push({ label, count });
  }
  for (const e of out.values()) e.labels.sort((a, b) => b.count - a.count || a.label.localeCompare(b.label));
  return [...out.values()].sort((a, b) => b.total - a.total || a.technology.localeCompare(b.technology));
}
