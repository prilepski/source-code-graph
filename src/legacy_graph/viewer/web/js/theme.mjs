// theme.json (generated from schema/ by the server side) turned into a Cytoscape style sheet. Selectors are built from class names
// that come from the schema's labels and relationship types (sanitised the same way the elements' classes are), never from node data.
import { classSafe } from './shape.mjs';

export function nodeStyleFor(theme, label) {
  return theme?.nodes?.[label] ?? theme?.fallback?.node ?? { color: '#6b7280', shape: 'ellipse', technology: 'Other' };
}

export function edgeStyleFor(theme, rel) {
  return theme?.edges?.[rel] ?? theme?.fallback?.edge ?? { color: '#6b7280', style: 'solid', category: 'other' };
}

export function cyStyle(theme, { dark = false } = {}) {
  const text = dark ? '#e5e7eb' : '#1f2937';
  const outline = dark ? '#111827' : '#ffffff';
  const style = [
    { selector: 'node', style: { label: 'data(name)', 'font-size': 10, color: text, 'text-outline-color': outline, 'text-outline-width': 2, 'text-valign': 'bottom',
                                  'text-margin-y': 3, 'text-wrap': 'ellipsis', 'text-max-width': 150, width: 22, height: 22, 'background-color': theme?.fallback?.node?.color ?? '#6b7280',
                                  'border-width': 0, 'border-color': text } },
    { selector: 'node:parent', style: { 'background-opacity': 0.12, 'border-width': 1, 'text-valign': 'top', 'text-margin-y': -3, shape: 'round-rectangle', padding: 12 } },
    { selector: 'edge', style: { width: 1.5, 'curve-style': 'bezier', 'target-arrow-shape': 'triangle', 'arrow-scale': 0.9, 'line-color': theme?.fallback?.edge?.color ?? '#6b7280',
                                  'target-arrow-color': theme?.fallback?.edge?.color ?? '#6b7280', label: 'data(rel)', 'font-size': 8, color: text, 'text-outline-color': outline,
                                  'text-outline-width': 2, 'text-rotation': 'autorotate', 'min-zoomed-font-size': 7 } },
  ];
  for (const [label, s] of Object.entries(theme?.nodes ?? {})) {
    style.push({ selector: `node.l-${classSafe(label)}`, style: { 'background-color': s.color, shape: s.shape || 'ellipse' } });
  }
  for (const [rel, s] of Object.entries(theme?.edges ?? {})) {
    style.push({ selector: `edge.r-${classSafe(rel)}`, style: { 'line-color': s.color, 'target-arrow-color': s.color, 'line-style': s.style === 'dashed' ? 'dashed' : 'solid' } });
  }
  style.push(
    { selector: 'edge.conf-mid', style: { opacity: 0.75 } },
    { selector: 'edge.conf-low', style: { opacity: 0.55, 'line-style': 'dotted' } },
    { selector: 'node.o-vendor', style: { opacity: 0.6, 'border-width': 1, 'border-style': 'dotted' } },
    { selector: 'node.start', style: { 'border-width': 3, 'border-color': '#ef4444', width: 30, height: 30 } },
    { selector: 'node.member', style: { 'border-width': 2, 'border-color': '#f59e0b' } },
    { selector: 'node.truncated', style: { 'border-width': 3, 'border-style': 'dashed', 'border-color': '#f59e0b' } },
    { selector: 'node:selected', style: { 'border-width': 4, 'border-color': '#2563eb', 'border-style': 'solid' } },
    { selector: 'edge:selected', style: { width: 3.5, 'line-color': '#2563eb', 'target-arrow-color': '#2563eb', opacity: 1 } },
    { selector: '.faded', style: { opacity: 0.2 } },
  );
  return style;
}

// A legend from the labels actually on the canvas.
export function legendEntries(theme, labels) {
  return [...new Set(labels)].sort().map((label) => ({ label, color: nodeStyleFor(theme, label).color, technology: nodeStyleFor(theme, label).technology }));
}
