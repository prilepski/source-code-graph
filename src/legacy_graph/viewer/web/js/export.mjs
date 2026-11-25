// Diagram export: the current graph as Graphviz DOT and as a Mermaid flowchart, for pasting into documents.
// Names, paths and relationship names come from the repository that was read, so they are escaped for the target syntax:
// quotes, backslashes, control characters and markup characters can neither break out of a label nor inject syntax.

const CONTROL = new RegExp('[\\u0000-\\u001f\\u007f-\\u009f\\u2028\\u2029]', 'g');

export function dotQuote(text) {
  const s = String(text ?? '').replace(/\r\n|\r|\n/g, ' ').replace(CONTROL, ' ');
  return `"${s.replace(/\\/g, '\\\\').replace(/"/g, '\\"')}"`;
}

// A DOT label with a line break between the name and the label; the break is the two characters `\n` that DOT understands inside quotes.
function dotLabel(name, label) {
  const q = (t) => dotQuote(t).slice(1, -1);
  return `"${q(name)}\\n${q(label)}"`;
}

export function toDot(graph, { name = 'legacy_graph', rankdir = 'LR' } = {}) {
  const lines = [`digraph ${dotQuote(name)} {`, `  rankdir=${rankdir === 'TB' ? 'TB' : 'LR'};`, '  node [shape=box, fontname="Helvetica", fontsize=10];', '  edge [fontname="Helvetica", fontsize=9];'];
  for (const n of graph.nodes) lines.push(`  ${dotQuote(n.id)} [label=${dotLabel(n.name, n.label)}];`);
  for (const e of graph.edges) {
    const style = e.rel.startsWith('LIKELY_') ? ', style=dashed' : '';
    lines.push(`  ${dotQuote(e.source)} -> ${dotQuote(e.target)} [label=${dotQuote(e.rel)}${style}];`);
  }
  lines.push('}');
  return lines.join('\n') + '\n';
}

// Mermaid: ids are synthetic (n0, n1, ...); text goes inside quotes with the characters Mermaid treats specially written as entity codes.
export function mermaidText(text) {
  return String(text ?? '').replace(/\r\n|\r|\n/g, ' ').replace(CONTROL, ' ')
    .replace(/#/g, '#35;').replace(/"/g, '#quot;').replace(/&/g, '#amp;').replace(/</g, '#lt;').replace(/>/g, '#gt;')
    .replace(/\|/g, '#124;').replace(/`/g, '#96;').replace(/\\/g, '#92;');
}

export function toMermaid(graph, { direction = 'LR' } = {}) {
  const ids = new Map(graph.nodes.map((n, i) => [n.id, `n${i}`]));
  const lines = [`flowchart ${direction === 'TB' ? 'TB' : 'LR'}`];
  for (const n of graph.nodes) lines.push(`  ${ids.get(n.id)}["${mermaidText(n.name)}<br/>${mermaidText(n.label)}"]`);
  for (const e of graph.edges) {
    const a = ids.get(e.source);
    const b = ids.get(e.target);
    if (a && b) lines.push(`  ${a} -->|${mermaidText(e.rel).replace(/[^A-Za-z0-9_#;]/g, '')}| ${b}`);
  }
  return lines.join('\n') + '\n';
}
