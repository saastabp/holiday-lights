// Text rules shared with the server (backend/holiday_lights/validation.py): how a note is cleaned up and
// counted against the limits. The steps run in the server's order, and shared/text-cases.json tests both.

// Control, surrogate, private-use and unassigned code points are removed...
const DROPPED = /[\p{Cc}\p{Cs}\p{Co}\p{Cn}]/gu;
// ...except these controls, which Python's str.isspace() counts as whitespace: they become spaces.
const CONTROL_SPACES = new Set(['\t', '\n', '\v', '\f', '\r', '\u{1c}', '\u{1d}', '\u{1e}', '\u{1f}', '\u{85}']);
// Format characters (bidi overrides, the byte order mark) are removed, except the zero-width joiner that
// emoji sequences need.
const FORMAT = /\p{Cf}/gu;
const ZERO_WIDTH_JOINER = '\u{200d}';
const WHITESPACE = /\s+/gu;

/**
 * Clean text the way the server does: NFC, control and format characters removed, whitespace
 * collapsed, ends trimmed.
 * @param {string} value
 * @returns {string}
 */
export function normalizeText(value) {
  return value
    .normalize('NFC')
    .replace(DROPPED, (char) => (CONTROL_SPACES.has(char) ? ' ' : ''))
    .replace(FORMAT, (char) => (char === ZERO_WIDTH_JOINER ? char : ''))
    .replace(WHITESPACE, ' ')
    .trim();
}

/**
 * Count characters as the server does (code points of the cleaned text).
 * @param {string} value
 * @returns {number}
 */
export function charCount(value) {
  return [...normalizeText(value)].length;
}

/**
 * Characters left before the limit (negative when over).
 * @param {string} value
 * @param {number} max
 * @returns {number}
 */
export function charsLeft(value, max) {
  return max - charCount(value);
}
