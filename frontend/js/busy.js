// Shows that a request is under way on the button that sent it: a turning wreath and a label saying what is
// happening, then a hint under it if the wait runs long. A note's first screening on a fresh server can take
// several seconds (PLAN 7.5), and a greyed-out button alone looks broken.

// Long enough that most requests finish first; short enough that a cold start doesn't feel stuck.
const SLOW_HINT_MS = 3000;
const BUSY_CLASS = 'button--busy';

/**
 * Show a button as busy until the returned function is called. Whether it can be pressed stays the
 * caller's to decide, as it is when idle.
 * @param {HTMLButtonElement} button The button that sent the request.
 * @param {HTMLElement} hint An empty `role="status"` element under it, which announces the hint when it
 *   appears.
 * @param {{label: string, slowHint: string}} text What the button says while busy, and the hint shown if
 *   the request takes a while.
 * @returns {() => void} Puts the button, its form and the hint back as they were.
 */
export function showBusy(button, hint, text) {
  const idleLabel = button.textContent ?? '';
  button.classList.add(BUSY_CLASS);
  button.textContent = text.label;
  button.form?.setAttribute('aria-busy', 'true');
  const timer = setTimeout(() => {
    hint.textContent = text.slowHint;
  }, SLOW_HINT_MS);
  return () => {
    clearTimeout(timer);
    button.classList.remove(BUSY_CLASS);
    button.textContent = idleLabel;
    button.form?.removeAttribute('aria-busy');
    hint.textContent = '';
  };
}
