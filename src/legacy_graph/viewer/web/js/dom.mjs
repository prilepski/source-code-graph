// DOM helpers. Everything on the page that comes from the graph (names, paths, snippets, messages) is untrusted text:
// it is only ever placed with textContent / text nodes. There is deliberately no way here to pass markup, a style string,
// an event-handler attribute or a URL attribute: `h` accepts a short list of plain attributes and throws on anything else.

export const SAFE_ATTRIBUTES = new Set([
  'id', 'class', 'type', 'title', 'value', 'placeholder', 'for', 'role', 'name', 'min', 'max', 'step', 'checked', 'disabled', 'hidden',
  'readonly', 'rows', 'cols', 'colspan', 'tabindex', 'selected', 'open', 'aria-label', 'aria-expanded', 'aria-selected', 'aria-live',
  'aria-controls', 'aria-current', 'aria-pressed', 'autocomplete', 'spellcheck', 'wrap', 'scope',
]);

export function isSafeAttribute(name) {
  return SAFE_ATTRIBUTES.has(name) || /^data-[a-z0-9-]+$/.test(name);
}

export function makeH(doc) {
  return function h(tag, attrs, ...children) {
    const el = doc.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k === 'text') { el.textContent = String(v); continue; }
      if (!isSafeAttribute(k)) throw new Error(`attribute not allowed in h(): ${k}`);
      el.setAttribute(k, v === true ? '' : String(v));
    }
    for (const c of children.flat(Infinity)) {
      if (c === null || c === undefined || c === false) continue;
      el.append(typeof c === 'object' ? c : doc.createTextNode(String(c)));
    }
    return el;
  };
}

export const h = (...args) => makeH(globalThis.document)(...args);

export function clear(el) {
  el.replaceChildren();
  return el;
}

// Text for a location: "file:line", "file", or "" (never throws on odd values).
export function location(file, line) {
  if (!file) return '';
  return line ? `${file}:${line}` : String(file);
}

export function formatConfidence(c) {
  return typeof c === 'number' && Number.isFinite(c) ? c.toFixed(2).replace(/0+$/, '').replace(/\.$/, '.0') : '?';
}
