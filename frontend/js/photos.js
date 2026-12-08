// Photos in the browser (PLAN §5.5): shrink each picture and re-encode it as a JPEG, which drops its
// metadata (GPS included), then upload it straight to S3 with the presigned POST the API issues, showing
// progress. A failed upload can be retried. The server re-encodes and screens it again either way.

import { api, ApiError, describeError } from './api.js';
import { fitWithin } from './image-size.js';

// PLAN §5.5. The second quality is only for a picture still over the size limit at the first.
const JPEG_QUALITIES = [0.85, 0.7];
const UPLOAD_TIMEOUT_MS = 120000;
// Targets live 10 minutes (PLAN §8.2); a retry after this asks for a new one instead.
const TARGET_REUSE_MS = 9 * 60 * 1000;
const HTTP_SUCCESS_MIN = 200;
const HTTP_SUCCESS_MAX = 299;
// S3 refuses an expired or mismatched POST policy with 403.
const HTTP_FORBIDDEN = 403;
const HTTP_TOO_MANY_REQUESTS = 429;
// The form field S3 reads the file from; it must come after every policy field.
const FILE_FIELD = 'file';
const FILE_NAME = 'photo.jpg';

const NOT_A_PICTURE = "That file isn't a picture this browser can open.";
const TOO_LARGE = 'That picture is too large, even after shrinking it.';
const TOO_SMALL = 'That picture is too small.';
const UPLOAD_FAILED = 'The upload failed. Check your connection and try again.';
const UPLOAD_EXPIRED = 'The upload took too long. Try again.';
const REQUEST_FAILED = 'Could not start the upload.';

/**
 * @typedef {object} PhotoLimits From shared/settings.json.
 * @property {string} contentType
 * @property {number} minBytes
 * @property {number} maxBytes
 * @property {number} maxEdgePx
 * @property {number} perRequest
 */

/** @typedef {import('./api.js').UploadTarget} UploadTarget */
/** @typedef {'preparing' | 'uploading' | 'checking' | 'failed'} UploadStatus */

/**
 * @typedef {object} PhotoUpload One picture the visitor sent from this page, until the API lists it.
 * @property {number} key Local ID.
 * @property {string} placeId
 * @property {UploadStatus} status "checking" means uploaded and waiting for screening.
 * @property {number} progress 0 to 1 while uploading.
 * @property {string | null} preview Object URL of the JPEG that is sent; null if it couldn't be made.
 * @property {string | null} message Why it failed; safe to show.
 * @property {boolean} retryable
 * @property {string | null} photoId Once a target was issued.
 * @property {number | null} sentAt When it finished uploading (ms since the epoch).
 */

/**
 * @typedef {object} UploadRecord
 * @property {PhotoUpload} entry What the page shows.
 * @property {Blob | null} jpeg
 * @property {UploadTarget | null} target
 * @property {number} issuedAt When the target was issued (ms since the epoch).
 */

/** A problem with one picture, with a message that is safe to show. */
export class PhotoError extends Error {
  /**
   * @param {string} message
   * @param {number} [status] HTTP status of a failed upload.
   */
  constructor(message, status) {
    super(message);
    this.name = 'PhotoError';
    this.status = status;
  }
}

/**
 * @param {HTMLCanvasElement} canvas
 * @param {string} type
 * @param {number} quality
 * @returns {Promise<Blob>}
 */
function encode(canvas, type, quality) {
  return new Promise((resolve, reject) => {
    canvas.toBlob(
      (blob) => {
        if (blob) {
          resolve(blob);
        } else {
          reject(new PhotoError(NOT_A_PICTURE));
        }
      },
      type,
      quality,
    );
  });
}

/**
 * Decode a picture (the browser converts HEIC where it can) and re-encode it as a JPEG within the limits.
 * Drawing on a canvas keeps only the pixels, so no metadata survives.
 * @param {Blob} file
 * @param {PhotoLimits} limits
 * @returns {Promise<Blob>}
 * @throws {PhotoError} If it can't be opened, or is too large or small even after shrinking.
 */
export async function prepareJpeg(file, limits) {
  /** @type {ImageBitmap} */
  let bitmap;
  try {
    bitmap = await createImageBitmap(file, { imageOrientation: 'from-image' });
  } catch {
    throw new PhotoError(NOT_A_PICTURE);
  }
  try {
    const size = fitWithin(bitmap.width, bitmap.height, limits.maxEdgePx);
    const canvas = document.createElement('canvas');
    canvas.width = size.width;
    canvas.height = size.height;
    const context = canvas.getContext('2d');
    if (!context) {
      throw new PhotoError(NOT_A_PICTURE);
    }
    context.drawImage(bitmap, 0, 0, size.width, size.height);
    for (const quality of JPEG_QUALITIES) {
      const jpeg = await encode(canvas, limits.contentType, quality);
      if (jpeg.size < limits.minBytes) {
        throw new PhotoError(TOO_SMALL);
      }
      if (jpeg.size <= limits.maxBytes) {
        return jpeg;
      }
    }
    throw new PhotoError(TOO_LARGE);
  } finally {
    bitmap.close();
  }
}

/**
 * POST one JPEG to its presigned target.
 * @param {UploadTarget} target
 * @param {Blob} jpeg
 * @param {(fraction: number) => void} onProgress
 * @returns {Promise<void>}
 * @throws {PhotoError} If the upload fails; `status` is set when S3 answered.
 */
export function uploadToTarget(target, jpeg, onProgress) {
  return new Promise((resolve, reject) => {
    const form = new FormData();
    for (const [name, value] of Object.entries(target.fields)) {
      form.append(name, value);
    }
    form.append(FILE_FIELD, jpeg, FILE_NAME);
    const request = new XMLHttpRequest();
    request.open('POST', target.url);
    request.timeout = UPLOAD_TIMEOUT_MS;
    request.upload.addEventListener('progress', (event) => {
      if (event.lengthComputable) {
        onProgress(event.loaded / event.total);
      }
    });
    request.addEventListener('load', () => {
      if (request.status >= HTTP_SUCCESS_MIN && request.status <= HTTP_SUCCESS_MAX) {
        resolve();
      } else {
        const message = request.status === HTTP_FORBIDDEN ? UPLOAD_EXPIRED : UPLOAD_FAILED;
        reject(new PhotoError(message, request.status));
      }
    });
    request.addEventListener('error', () => reject(new PhotoError(UPLOAD_FAILED)));
    request.addEventListener('timeout', () => reject(new PhotoError(UPLOAD_FAILED)));
    request.send(form);
  });
}

/**
 * Whether asking again could work: not for a bad request, a missing display or a full one.
 * @param {unknown} error
 * @returns {boolean}
 */
function canRetry(error) {
  if (!(error instanceof ApiError)) {
    return true;
  }
  return error.status === 0 || error.status >= HTTP_TOO_MANY_REQUESTS;
}

/** The visitor's uploads on this page, by display, with their progress; the panel renders them. */
export class PhotoUploads {
  /**
   * @param {PhotoLimits} limits
   * @param {(placeId: string) => void} onChange Called whenever a display's uploads change.
   */
  constructor(limits, onChange) {
    this.limits = limits;
    this.onChange = onChange;
    /** @type {UploadRecord[]} */
    this.records = [];
    this.nextKey = 1;
  }

  /**
   * @param {string} placeId
   * @returns {PhotoUpload[]}
   */
  forDisplay(placeId) {
    return this.records.filter((record) => record.entry.placeId === placeId).map((record) => record.entry);
  }

  /**
   * Forget uploads the API now lists as approved. Everything else stays until the page is reloaded:
   * failures, so the visitor sees them, and rejected photos, which never appear (the panel relabels them
   * once it stops polling).
   * @param {string} placeId
   * @param {string[]} approvedIds
   */
  settle(placeId, approvedIds) {
    const approved = new Set(approvedIds);
    const keep = [];
    for (const record of this.records) {
      const { entry } = record;
      if (entry.placeId === placeId && entry.photoId !== null && approved.has(entry.photoId)) {
        if (entry.preview) {
          URL.revokeObjectURL(entry.preview);
        }
      } else {
        keep.push(record);
      }
    }
    this.records = keep;
  }

  /**
   * Prepare pictures, ask for their upload targets and upload them one after another.
   * @param {string} placeId
   * @param {File[]} files
   * @returns {Promise<number>} How many were uploaded and are now being checked.
   * @throws {PhotoError} If more pictures were chosen than one request allows.
   */
  async add(placeId, files) {
    if (files.length > this.limits.perRequest) {
      throw new PhotoError(`Choose up to ${this.limits.perRequest} photos at a time.`);
    }
    const records = files.map(() => this.track(placeId));
    this.onChange(placeId);
    /** @type {UploadRecord[]} */
    const ready = [];
    for (const [index, file] of files.entries()) {
      const record = records[index];
      try {
        record.jpeg = await prepareJpeg(file, this.limits);
        record.entry.preview = URL.createObjectURL(record.jpeg);
        ready.push(record);
      } catch (error) {
        this.fail(record, error, false);
      }
    }
    this.onChange(placeId);
    if (ready.length > 0) {
      await this.issueTargets(placeId, ready);
    }
    let checking = 0;
    for (const record of ready) {
      if (record.target && (await this.upload(record))) {
        checking += 1;
      }
    }
    return checking;
  }

  /**
   * Try a failed upload again, with a new target if the old one has expired.
   * @param {number} key
   * @returns {Promise<boolean>} Whether it was uploaded.
   */
  async retry(key) {
    const record = this.records.find((item) => item.entry.key === key);
    if (!record || !record.jpeg || !record.entry.retryable) {
      return false;
    }
    const { placeId } = record.entry;
    if (!record.target || Date.now() - record.issuedAt > TARGET_REUSE_MS) {
      record.target = null;
      record.entry.status = 'preparing';
      record.entry.message = null;
      this.onChange(placeId);
      await this.issueTargets(placeId, [record]);
      if (!record.target) {
        return false;
      }
    }
    return this.upload(record);
  }

  /**
   * @param {string} placeId
   * @returns {UploadRecord}
   */
  track(placeId) {
    /** @type {UploadRecord} */
    const record = {
      entry: {
        key: this.nextKey++,
        placeId,
        status: 'preparing',
        progress: 0,
        preview: null,
        message: null,
        retryable: false,
        photoId: null,
        sentAt: null,
      },
      jpeg: null,
      target: null,
      issuedAt: 0,
    };
    this.records.push(record);
    return record;
  }

  /**
   * @param {UploadRecord} record
   * @param {unknown} error
   * @param {boolean} retryable
   */
  fail(record, error, retryable) {
    record.entry.status = 'failed';
    record.entry.retryable = retryable;
    record.entry.message =
      error instanceof PhotoError ? error.message : describeError(error, REQUEST_FAILED).message;
    this.onChange(record.entry.placeId);
  }

  /**
   * One API call for all the records' targets (each target also creates a pending photo item).
   * @param {string} placeId
   * @param {UploadRecord[]} records Each with its JPEG.
   */
  async issueTargets(placeId, records) {
    try {
      const sizes = records.map((record) => record.jpeg?.size ?? 0);
      const { uploads } = await api.requestPhotoUploads(placeId, sizes, this.limits.contentType);
      uploads.forEach((target, index) => {
        const record = records[index];
        record.target = target;
        record.issuedAt = Date.now();
        record.entry.photoId = target.photoId;
      });
    } catch (error) {
      for (const record of records) {
        this.fail(record, error, canRetry(error));
      }
    }
  }

  /**
   * @param {UploadRecord} record With a target and a JPEG.
   * @returns {Promise<boolean>} Whether it was uploaded.
   */
  async upload(record) {
    const { entry, target, jpeg } = record;
    if (!target || !jpeg) {
      return false;
    }
    entry.status = 'uploading';
    entry.progress = 0;
    entry.message = null;
    this.onChange(entry.placeId);
    try {
      await uploadToTarget(target, jpeg, (fraction) => {
        entry.progress = fraction;
        this.onChange(entry.placeId);
      });
    } catch (error) {
      if (error instanceof PhotoError && error.status === HTTP_FORBIDDEN) {
        // The policy expired (or was refused): the retry asks for a new target.
        record.target = null;
      }
      this.fail(record, error, true);
      return false;
    }
    entry.status = 'checking';
    entry.progress = 1;
    entry.sentAt = Date.now();
    this.onChange(entry.placeId);
    return true;
  }
}
