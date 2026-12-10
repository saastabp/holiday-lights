// fetch wrapper for the API: JSON in and out, a timeout on every call, a correlation ID per request,
// and errors turned into ApiError with a message that is safe to show.

import { config } from './config.js';
import { log } from './log.js';

// Longer than the API Lambda's 15 s timeout: adding a note waits for its screening (PLAN 7.5).
const TIMEOUT_MS = 20000;
const NETWORK_MESSAGE = 'Network problem. Check your connection and try again.';
const GENERIC_MESSAGE = 'Something went wrong. Please try again.';

/**
 * @typedef {object} DisplaySummary
 * @property {string} placeId
 * @property {number} lat
 * @property {number} lng
 * @property {number} noteCount
 * @property {number} photoCount
 * @property {string} [summary]
 * @property {string} [thumbUrl] Site path of the first approved photo's thumbnail.
 */

/**
 * @typedef {object} Photo An approved photo; the URLs are site paths (see links.mediaUrl).
 * @property {string} id
 * @property {string} url
 * @property {string} thumbUrl
 * @property {string} [caption] Also its alt text.
 */

/**
 * @typedef {object} UploadTarget A presigned POST for one photo, valid for 10 minutes.
 * @property {string} photoId
 * @property {string} url
 * @property {Record<string, string>} fields Form fields to send before the file.
 */

/**
 * @typedef {object} Note
 * @property {string} id
 * @property {string} text
 * @property {string} createdAt ISO 8601 UTC.
 */

/**
 * @typedef {object} DisplayDetails
 * @property {string} placeId
 * @property {number} lat
 * @property {number} lng
 * @property {Note[]} notes
 * @property {Photo[]} photos
 */

/** @typedef {DisplaySummary & {distanceM: number}} NearbyDisplay A display already on the map near a candidate. */

/**
 * @typedef {object} Candidate
 * @property {string} placeId
 * @property {string} address Shown, never stored.
 * @property {number} lat
 * @property {number} lng
 * @property {boolean} partialMatch
 * @property {NearbyDisplay[]} [nearby] Other displays close enough to be the same lights, nearest first.
 *   Absent from an API older than M2, so the page works whichever is deployed first.
 */

/**
 * @typedef {object} AddResult
 * @property {DisplaySummary} display
 * @property {boolean} created
 * @property {boolean} [noteAdded] On a display already on the map: the note was saved.
 * @property {boolean} [noteHeld] The note was saved but held for the owner to check (PLAN 7.5).
 */

/** @typedef {{note: Note} | {held: true}} AddNoteResult Published, or held for the owner to check. */

/** @typedef {{placeId: string} | {address: string} | {lat: number, lng: number}} GeocodeQuery */

/**
 * @typedef {object} ReportBody
 * @property {string} placeId
 * @property {{type: 'display' | 'note' | 'photo', id?: string}} target
 * @property {string} reason
 * @property {string} [details]
 */

export class ApiError extends Error {
  /**
   * @param {number} status HTTP status (0 when the network failed).
   * @param {string} code Error code from the API, or "network".
   * @param {string} message Safe to show.
   * @param {string} correlationId Shown so a visitor can quote it.
   */
  constructor(status, code, message, correlationId) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.correlationId = correlationId;
  }
}

/** The API's code for a note that screening refused; nothing was saved (PLAN 7.5). */
const NOTE_REJECTED = 'note_rejected';

/**
 * Whether a failed call was a note that screening refused, which is shown under the note so it can be edited.
 * @param {unknown} error
 * @returns {error is ApiError}
 */
export function isNoteRejected(error) {
  return error instanceof ApiError && error.code === NOTE_REJECTED;
}

/**
 * The message to show for a failed call: the API's own message and reference, or the fallback for
 * anything else (which is logged, since it is a bug rather than a refusal).
 * @param {unknown} error
 * @param {string} fallback
 * @returns {{message: string, reference?: string}}
 */
export function describeError(error, fallback) {
  if (error instanceof ApiError) {
    return { message: error.message, reference: error.correlationId };
  }
  log.error(fallback, error);
  return { message: fallback };
}

/**
 * Read the error fields from a JSON body, if present.
 * @param {unknown} data
 * @returns {{code?: string, message?: string, correlationId?: string}}
 */
function errorFields(data) {
  if (typeof data !== 'object' || data === null) {
    return {};
  }
  const body = /** @type {{error?: {code?: unknown, message?: unknown}, correlationId?: unknown}} */ (data);
  return {
    code: typeof body.error?.code === 'string' ? body.error.code : undefined,
    message: typeof body.error?.message === 'string' ? body.error.message : undefined,
    correlationId: typeof body.correlationId === 'string' ? body.correlationId : undefined,
  };
}

/**
 * Call the API.
 * @param {'GET' | 'POST'} method
 * @param {string} path Starting with "/".
 * @param {object} [body]
 * @returns {Promise<unknown>}
 */
async function call(method, path, body) {
  const correlationId = crypto.randomUUID();
  /** @type {Record<string, string>} */
  const headers = { 'X-Correlation-Id': correlationId };
  if (body !== undefined) {
    headers['Content-Type'] = 'application/json';
  }
  let response;
  try {
    response = await fetch(`${config.apiBase}${path}`, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
  } catch {
    throw new ApiError(0, 'network', NETWORK_MESSAGE, correlationId);
  }
  /** @type {unknown} */
  let data;
  try {
    data = await response.json();
  } catch {
    data = null;
  }
  if (!response.ok) {
    const fields = errorFields(data);
    throw new ApiError(
      response.status,
      fields.code ?? 'internal',
      fields.message ?? GENERIC_MESSAGE,
      fields.correlationId ?? response.headers.get('x-correlation-id') ?? correlationId,
    );
  }
  return data;
}

/**
 * Build a query string.
 * @param {Record<string, string | undefined>} params
 * @returns {string}
 */
function query(params) {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined) {
      search.set(key, value);
    }
  }
  const text = search.toString();
  return text ? `?${text}` : '';
}

export const api = {
  /**
   * @param {number} season
   * @returns {Promise<{season: number, displays: DisplaySummary[]}>}
   */
  async listDisplays(season) {
    return /** @type {{season: number, displays: DisplaySummary[]}} */ (
      await call('GET', `/displays${query({ year: String(season) })}`)
    );
  },

  /**
   * @param {string} placeId
   * @param {number} season
   * @returns {Promise<DisplayDetails>}
   */
  async getDisplay(placeId, season) {
    const path = `/displays/${encodeURIComponent(placeId)}${query({ year: String(season) })}`;
    return /** @type {DisplayDetails} */ (await call('GET', path));
  },

  /**
   * @param {GeocodeQuery} lookup
   * @returns {Promise<{candidates: Candidate[]}>}
   */
  async geocode(lookup) {
    return /** @type {{candidates: Candidate[]}} */ (await call('POST', '/geocode', lookup));
  },

  /**
   * @param {string} placeId
   * @param {string} note Empty for none.
   * @returns {Promise<AddResult>}
   */
  async addDisplay(placeId, note) {
    const body = note ? { placeId, note } : { placeId };
    return /** @type {AddResult} */ (await call('POST', '/displays', body));
  },

  /**
   * @param {string} placeId
   * @param {string} text
   * @returns {Promise<AddNoteResult>}
   */
  async addNote(placeId, text) {
    const path = `/displays/${encodeURIComponent(placeId)}/notes`;
    return /** @type {AddNoteResult} */ (await call('POST', path, { text }));
  },

  /**
   * Ask for upload targets: one pending photo per size, each with its own presigned POST.
   * @param {string} placeId
   * @param {number[]} sizes Byte sizes of the JPEGs to upload.
   * @param {string} contentType Always "image/jpeg" (from the shared settings).
   * @returns {Promise<{uploads: UploadTarget[]}>}
   */
  async requestPhotoUploads(placeId, sizes, contentType) {
    const path = `/displays/${encodeURIComponent(placeId)}/photos`;
    const files = sizes.map((size) => ({ contentType, size }));
    return /** @type {{uploads: UploadTarget[]}} */ (await call('POST', path, { files }));
  },

  /**
   * @param {ReportBody} report
   * @returns {Promise<void>}
   */
  async report(report) {
    await call('POST', '/reports', report);
  },
};
