// Coverage: how complete is the graph? Counts by technology and label, origin and producer; parse failures; unresolved references by kind.
// From the database (graph_stats and coverage details) and from the build's coverage report when it is present.
import { h, clear, location } from '../dom.mjs';
import { dataTable, notes } from '../components.mjs';
import { countsByTechnology } from '../shape.mjs';

const fmt = (n) => (typeof n === 'number' ? n.toLocaleString('en-US') : String(n ?? ''));

function bars(entries, total) {
  return dataTable(['', 'count', 'share'], entries.map(([k, v]) => [k, fmt(v), h('progress', { max: total || 1, value: v, title: `${v} of ${total}` })]));
}

function section(title, ...body) {
  return h('section', { class: 'card' }, h('h3', { text: title }), ...body);
}

function adapterBlock(report) {
  const blocks = [];
  for (const [kind, label] of [['adapters', 'Adapter'], ['linkers', 'Linker']]) {
    for (const [name, v] of Object.entries(report[kind] || {})) {
      const perRepo = kind === 'adapters' ? Object.entries(v) : [['', v]];
      for (const [repo, st] of perRepo) {
        const flat = Object.entries(st || {}).filter(([, x]) => typeof x !== 'object' || x === null).map(([k, x]) => [k, fmt(x)]);
        const nested = Object.entries(st || {}).filter(([, x]) => x && typeof x === 'object' && !Array.isArray(x));
        const body = [dataTable(['statistic', 'value'], flat)];
        for (const [k, x] of nested.slice(0, 6)) body.push(h('details', null, h('summary', { text: k }), dataTable(['key', 'value'], Object.entries(x).slice(0, 40).map(([a, b]) => [a, typeof b === 'object' ? JSON.stringify(b) : fmt(b)]))));
        blocks.push(h('details', null, h('summary', { text: `${label} ${name}${repo ? ` on ${repo}` : ''}` }), ...body));
      }
    }
  }
  return blocks;
}

export function createCoverage(ctx, root) {
  const body = h('div', { class: 'coverage' });
  root.append(body);
  let loaded = false;

  async function load() {
    clear(body).append(h('p', { class: 'muted', text: 'Loading coverage...' }));
    let res;
    try {
      res = await ctx.call('coverage');
    } catch (e) {
      clear(body).append(h('p', { class: 'warn', text: e.message }));
      return;
    }
    const { stats, details, report, manifest } = res;
    clear(body);
    const totalNodes = stats.nodes.total;
    body.append(h('p', { class: 'summary' }, `${fmt(totalNodes)} nodes, ${fmt(stats.edges.total)} edges. Totals are for the whole database; the trust filters apply to traversals, not to these counts.`));
    if (manifest) {
      body.append(section('Build', dataTable(['item', 'value'], [['built at', manifest.built_at], ['tool version', manifest.tool && manifest.tool.version], ['schema version', manifest.schema_version],
        ...(manifest.repositories || []).map((r) => [`repository ${r.name}`, `${r.ref || 'no ref'} ${r.commit ? r.commit.slice(0, 12) : 'no commit recorded'}`])])));
    }
    body.append(notes(res.query_notes));

    const tech = countsByTechnology(stats.nodes.by_label, ctx.theme);
    body.append(section('Nodes by technology and label', ...tech.map((t) => h('details', { open: true }, h('summary', { text: `${t.technology}: ${fmt(t.total)}` }), bars(t.labels.map((l) => [l.label, l.count]), totalNodes)))));
    body.append(section('Nodes by origin', bars(Object.entries(stats.nodes.by_origin), totalNodes)));
    body.append(section('Files by origin', bars(Object.entries(stats.coverage.files), Object.values(stats.coverage.files).reduce((a, b) => a + b, 0))));
    body.append(section('By producer', h('h4', { text: 'Nodes' }), bars(Object.entries(stats.nodes.by_producer), totalNodes), h('h4', { text: 'Edges' }), bars(Object.entries(stats.edges.by_producer), stats.edges.total)));
    body.append(section('Edges by relationship and evidence class', h('h4', { text: 'Relationship' }), bars(Object.entries(stats.edges.by_relationship), stats.edges.total),
      h('h4', { text: 'Evidence class' }), bars(Object.entries(stats.edges.by_evidence_class), stats.edges.total),
      h('h4', { text: 'Confidence' }), bars(Object.entries(stats.edges.by_confidence), stats.edges.total)));

    // Per adapter (the producer of each row) and per technology: nodes, edges, unresolved by reason; parse errors per adapter (an error belongs to a file, not to a node).
    const bd = details.breakdown;
    if (bd) {
      const reasons = (d) => Object.entries(d.unresolved.by_kind).map(([k, n]) => `${k}: ${fmt(n)}`).join(', ');
      body.append(section('By adapter', h('p', { class: 'muted small', text: 'The adapter (or linker) that wrote each node, edge, unresolved reference and parse error.' }),
        dataTable(['adapter', 'nodes', 'edges', 'unresolved', 'parse errors', 'unresolved by reason'],
          Object.entries(bd.by_adapter).map(([p, d]) => [p, fmt(d.nodes), fmt(d.edges), fmt(d.unresolved.total), fmt(d.parse_errors), reasons(d)]))));
      body.append(section('By technology', h('p', { class: 'muted small', text: 'A node counts under its own label; an edge and an unresolved reference under the node they start from. Parse errors have no node: see By adapter.' }),
        dataTable(['technology', 'nodes', 'edges', 'unresolved', 'unresolved by reason'],
          Object.entries(bd.by_technology).map(([t, d]) => [t, fmt(d.nodes), fmt(d.edges), fmt(d.unresolved.total), reasons(d)]))));
    }

    const pf = Object.entries(stats.coverage.parse_failures_by_producer);
    body.append(section('Parse failures', pf.length ? bars(pf, pf.reduce((a, [, v]) => a + v, 0)) : h('p', { class: 'ok', text: 'None recorded.' }),
      (details.parse_errors || []).length ? dataTable(['file', 'message', 'producer'], details.parse_errors.map((p) => [location(p.file, p.line), p.message, p.producer])) : '',
      details.truncated ? h('p', { class: 'muted', text: 'Only the first failures are listed.' }) : ''));

    const un = stats.coverage.unresolved_references;
    const byKind = new Map();
    for (const u of un) byKind.set(u.kind, (byKind.get(u.kind) || 0) + u.count);
    const examples = new Map((details.unresolved_examples || []).map((e) => [e.kind, e.examples]));
    body.append(section('Unresolved references by kind', h('p', { class: 'muted small', text: 'Things an adapter saw but could not link to a node. They are listed, never guessed.' }),
      ...[...byKind.entries()].sort((a, b) => b[1] - a[1]).map(([kind, n]) => h('details', null, h('summary', { text: `${kind}: ${fmt(n)}` }),
        dataTable(['producer', 'count'], un.filter((u) => u.kind === kind).map((u) => [u.producer, fmt(u.count)])),
        dataTable(['example text', 'location', 'producer'], (examples.get(kind) || []).map((x) => [x.ref_text, location(x.file, x.line), x.producer]))))));

    if (report) {
      body.append(section('Build report', h('p', { class: 'muted small', text: res.report_matches_database === false ? 'The report is from a different build than the database being read.' : 'From reports/coverage.json.' }),
        dataTable(['item', 'value'], [['rejected records', fmt(report.rejected)], ['parse errors', fmt(report.parse_errors)], ['unresolved references', fmt(report.unresolved_references)],
          ['duplicate nodes merged', fmt(report.duplicate_nodes_merged)], ['duplicate edges dropped', fmt(report.duplicate_edges_dropped)]]),
        Object.keys(report.rejection_summary || {}).length ? bars(Object.entries(report.rejection_summary), report.rejected) : '', ...adapterBlock(report)));
    }
    loaded = true;
  }

  return { id: 'coverage', async show() { if (!loaded) await load(); }, async refresh() { loaded = false; await load(); } };
}
