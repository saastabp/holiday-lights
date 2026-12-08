// Element builder. Text is only ever set with textContent: there is no way to pass HTML through here.

/**
 * @typedef {object} ElementOptions
 * @property {string} [className] Space-separated classes.
 * @property {string} [text] Text content (never parsed as HTML).
 * @property {Record<string, string>} [attrs] Attributes, e.g. aria-label, href, type.
 */

/**
 * Create an element with optional classes, text, attributes and children.
 * @template {keyof HTMLElementTagNameMap} K
 * @param {K} tag
 * @param {ElementOptions} [options]
 * @param {Array<Node | string>} [children] Strings become text nodes.
 * @returns {HTMLElementTagNameMap[K]}
 */
export function el(tag, options = {}, children = []) {
  const node = document.createElement(tag);
  if (options.className) {
    node.className = options.className;
  }
  if (options.text !== undefined) {
    node.textContent = options.text;
  }
  for (const [name, value] of Object.entries(options.attrs ?? {})) {
    node.setAttribute(name, value);
  }
  for (const child of children) {
    node.append(typeof child === 'string' ? document.createTextNode(child) : child);
  }
  return node;
}

/**
 * Find a required element by ID.
 * @template {HTMLElement} T
 * @param {string} id
 * @param {new () => T} type Expected element class, e.g. HTMLButtonElement.
 * @returns {T}
 */
export function byId(id, type) {
  const node = document.getElementById(id);
  if (!(node instanceof type)) {
    throw new Error(`Missing #${id} (${type.name}) in index.html`);
  }
  return node;
}
