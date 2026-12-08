// When the panel looks again for the visitor's photos to be approved (PLAN §5.4); no DOM, so it runs in the
// node tests.

/**
 * @typedef {object} CheckedUpload
 * @property {string} status
 * @property {number | null} sentAt When the upload finished (ms since the epoch); null until then.
 */

/**
 * Whether to fetch the display again: an upload is being checked, and was sent less than `windowMs` ago.
 * Claude answers within seconds, so a photo still unchecked after the window waits for the owner, which
 * can take hours; reopening the panel shows it then.
 * @param {CheckedUpload[]} uploads
 * @param {number} now ms since the epoch
 * @param {number} windowMs
 * @returns {boolean}
 */
export function shouldPoll(uploads, now, windowMs) {
  return uploads.some(
    (upload) => upload.status === 'checking' && upload.sentAt !== null && now - upload.sentAt < windowMs,
  );
}
