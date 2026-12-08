import assert from 'node:assert/strict';
import { test } from 'node:test';

// A tiny stand-in for the browser document: enough to see what el() does with text.
class FakeNode {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.attributes = {};
    this.textContent = '';
    this.className = '';
  }

  setAttribute(name, value) {
    this.attributes[name] = value;
  }

  append(child) {
    this.children.push(child);
  }

  set innerHTML(_value) {
    throw new Error('innerHTML must never be used');
  }
}

globalThis.document = {
  createElement: (tag) => new FakeNode(tag),
  createTextNode: (text) => ({ text }),
};

const { el } = await import('../js/dom.js');

test('text is set as text, never parsed as HTML', () => {
  const hostile = '<img src=x onerror=alert(1)>';
  const node = el('p', { text: hostile, className: 'note', attrs: { title: hostile } }, ['tail <b>']);
  assert.equal(node.textContent, hostile);
  assert.equal(node.className, 'note');
  assert.equal(node.attributes.title, hostile);
  assert.deepEqual(node.children, [{ text: 'tail <b>' }]);
});
