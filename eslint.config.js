// ESLint for the frontend (PLAN §12.3): braces always, ===, no console, no implicit globals, no HTML sinks.
import js from '@eslint/js';
import globals from 'globals';

const NO_HTML_SINKS = [
  {
    selector: "AssignmentExpression[left.property.name=/^(innerHTML|outerHTML)$/]",
    message: 'Build the DOM with dom.js (textContent only); never assign HTML.',
  },
  {
    selector: "CallExpression[callee.property.name=/^(insertAdjacentHTML|write|writeln)$/]",
    message: 'Build the DOM with dom.js (textContent only); never insert HTML.',
  },
];

export default [
  js.configs.recommended,
  {
    files: ['frontend/**/*.js'],
    languageOptions: {
      ecmaVersion: 2023,
      sourceType: 'module',
      globals: { ...globals.browser, google: 'readonly' },
    },
    rules: {
      curly: ['error', 'all'],
      eqeqeq: ['error', 'always'],
      'no-console': 'error',
      'no-implicit-globals': 'error',
      'no-var': 'error',
      'prefer-const': 'error',
      'no-restricted-syntax': ['error', ...NO_HTML_SINKS],
    },
  },
  {
    // The one module allowed to write to the console.
    files: ['frontend/js/log.js'],
    rules: { 'no-console': 'off' },
  },
  {
    files: ['frontend/tests/**/*.js'],
    languageOptions: { globals: { ...globals.node } },
  },
  {
    // Generated per stage by the scripts (holds the Maps browser key); not source.
    ignores: ['frontend/js/config.js'],
  },
];
