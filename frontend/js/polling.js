// When the panel looks again for the visitor's photos to be approved, and when it stops (PLAN §5.5); no
// DOM, so it runs in the node tests.

/**
 * @typedef {object} CheckedUpload
 * @property {string} status
 * @property {number | null} sentAt When the upload finished (ms since the epoch); null until then.
 */

/**
 * How long an upload has been waiting for its check, or null if it isn't being checked.
 * @param {CheckedUpload} upload
 * @param {number} now ms since the epoch
 * @returns {number | null}
 */
function checkingFor(upload, now) {
  return upload.status === 'checking' && upload.sentAt !== null ? now - upload.sentAt : null;
}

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
  return uploads.some((upload) => {
    const waited = checkingFor(upload, now);
    return waited !== null && waited < windowMs;
  });
}

/**
 * Whether an upload is still unapproved after the window: rejected, or waiting for the owner. The page
 * can't tell which, so it says only that the photo isn't approved yet.
 * @param {CheckedUpload} upload
 * @param {number} now ms since the epoch
 * @param {number} windowMs
 * @returns {boolean}
 */
export function isOverdue(upload, now, windowMs) {
  const waited = checkingFor(upload, now);
  return waited !== null && waited >= windowMs;
}
