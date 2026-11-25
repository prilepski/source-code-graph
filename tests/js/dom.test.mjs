import test from 'node:test';
import assert from 'node:assert/strict';
import { makeH, isSafeAttribute, location, formatConfidence } from '../../src/legacy_graph/viewer/web/js/dom.mjs';

// A tiny fake DOM: enough to see what h() puts where.
class FakeNode { constructor(kind, tag) { this.kind = kind; this.tag = tag; this.children = []; this.attrs = {}; this._text = ''; } }
const doc = {
  createElement(tag) {
    const el = new FakeNode('el', tag);
    el.setAttribute = (k, v) => { el.attrs[k] = v; };
    el.append = (...kids) => { el.children.push(...kids); };
    Object.defineProperty(el, 'textContent', { get() { return el._text; }, set(v) { el._text = v; el.children = []; } });
    return el;
  },
  createTextNode(text) { const n = new FakeNode('text'); n.data = text; return n; },
};
const h = makeH(doc);

test('text goes in as text, never as markup', () => {
  const hostile = '<img src=x onerror=alert(1)>';
  const el = h('span', { text: hostile });
  assert.equal(el.textContent, hostile);
  assert.equal(el.children.length, 0, 'no child elements were created from the string');
  const el2 = h('div', null, hostile);
  assert.equal(el2.children.length, 1);
  assert.equal(el2.children[0].kind, 'text');
  assert.equal(el2.children[0].data, hostile);
});

test('attributes that can run code, load things or carry styles are refused', () => {
  for (const bad of ['onclick', 'onerror', 'href', 'src', 'style', 'srcdoc', 'formaction', 'xlink:href', 'download']) {
    assert.throws(() => h('a', { [bad]: 'javascript:alert(1)' }), /not allowed/, bad);
  }
  assert.equal(isSafeAttribute('data-id'), true);
  assert.equal(isSafeAttribute('data-'), false);
  assert.equal(isSafeAttribute('data-x onerror'), false);
});

test('null, undefined and false are skipped; arrays are flattened', () => {
  const el = h('ul', { class: 'a', hidden: true, title: null }, [h('li', { text: '1' }), null, [h('li', { text: '2' })]], false, 'tail');
  assert.equal(el.attrs.class, 'a');
  assert.equal(el.attrs.hidden, '');
  assert.ok(!('title' in el.attrs));
  assert.equal(el.children.length, 3);
});

test('location and confidence formatting never throw on odd values', () => {
  assert.equal(location('a/b.cs', 12), 'a/b.cs:12');
  assert.equal(location('a/b.cs', null), 'a/b.cs');
  assert.equal(location(null, 3), '');
  assert.equal(formatConfidence(0.8), '0.8');
  assert.equal(formatConfidence(1), '1.0');
  assert.equal(formatConfidence(undefined), '?');
  assert.equal(formatConfidence(NaN), '?');
});
