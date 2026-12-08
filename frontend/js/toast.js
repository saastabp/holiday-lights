// Short messages at the bottom of the screen, announced to screen readers. Never alert().

import { el } from './dom.js';

const TOAST_MS = 5000;
const ERROR_TOAST_MS = 9000;

/** @type {HTMLElement | null} */
let region = null;

/**
 * Set the live region toasts are added to.
 * @param {HTMLElement} container
 */
export function initToasts(container) {
  region = container;
}

/**
 * Show a message.
 * @param {string} message
 * @param {{tone?: 'info' | 'error', reference?: string}} [options] A reference (correlation ID) is shown
 *   on errors so a visitor can quote it.
 */
export function toast(message, options = {}) {
  if (!region) {
    return;
  }
  const tone = options.tone ?? 'info';
  const children = [el('span', { text: message })];
  if (options.reference) {
    children.push(el('span', { className: 'toast__ref', text: `Ref: ${options.reference}` }));
  }
  const node = el('div', { className: `toast toast--${tone}` }, children);
  region.append(node);
  setTimeout(() => node.remove(), tone === 'error' ? ERROR_TOAST_MS : TOAST_MS);
}
