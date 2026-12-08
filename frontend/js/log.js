// The only module that writes to the browser console; everything else logs through it.

const PREFIX = '[holiday-lights]';

export const log = {
  /**
   * Log a recoverable problem.
   * @param {string} message
   * @param {...unknown} details
   */
  warn(message, ...details) {
    console.warn(PREFIX, message, ...details);
  },

  /**
   * Log a failure.
   * @param {string} message
   * @param {...unknown} details
   */
  error(message, ...details) {
    console.error(PREFIX, message, ...details);
  },
};
