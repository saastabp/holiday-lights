// Card and panel for a selected display (PLAN §5.4). The card appears instantly from the list data; the
// panel loads the notes and photos from the API and the address live from Google (addresses are never
// stored). The visitor's own uploads show in the panel, marked "Checking…", until they are approved. A
// photo opens larger in the viewer (photo-viewer.js).

import { api, describeError, isNoteRejected } from './api.js';
import { showBusy } from './busy.js';
import { byId, el } from './dom.js';
import { NOTE_ADDED, NOTE_HELD, busyText, notesLabel, photosLabel } from './format.js';
import { directionsUrl } from './links.js';
import { log } from './log.js';
import { PhotoError } from './photos.js';
import { isOverdue, shouldPoll } from './polling.js';
import { charsLeft, normalizeText } from './text.js';
import { toast } from './toast.js';

const NO_SUMMARY = 'No description yet.';
const ADDRESS_FIELDS = ['formattedAddress'];
const PHOTO_ALT = 'Photo of these holiday lights';
const PHOTOS_SENT = 'Thanks! Your photo will appear after a quick check.';
const PERCENT = 100;
// While the visitor's photos are being checked, look for their approval this often, until this long after
// the last one was sent (see polling.js).
const POLL_INTERVAL_MS = 5000;
const POLL_WINDOW_MS = 60000;
/** @type {Record<import('./photos.js').UploadStatus, string>} */
const UPLOAD_STATUS = {
  preparing: 'Preparing…',
  uploading: 'Uploading…',
  checking: 'Checking…',
  failed: 'Not sent',
};
// Shown instead of "Checking…" once polling ends: true whether the photo was rejected or waits for review.
const NOT_APPROVED_YET = 'Not approved yet — it will appear here if it is.';

/** @typedef {import('./api.js').DisplaySummary} DisplaySummary */
/** @typedef {import('./api.js').DisplayDetails} Details */
/** @typedef {import('./api.js').Note} Note */
/** @typedef {import('./api.js').Photo} Photo */

/**
 * Everything an upload's element shows apart from its progress; when this changes, the element is rebuilt.
 * @param {PhotoUpload} upload
 * @param {boolean} overdue Still unapproved after polling ended (see polling.js).
 * @returns {string}
 */
function uploadSignature(upload, overdue) {
  const shown = [upload.status, upload.preview ?? '', upload.message ?? '', upload.retryable, overdue];
  return shown.map(String).join('|');
}
/** @typedef {import('./photos.js').PhotoUploads} PhotoUploads */
/** @typedef {import('./photos.js').PhotoUpload} PhotoUpload */
/** @typedef {import('./photo-viewer.js').PhotoViewer} PhotoViewer */
/** @typedef {import('./photo-viewer.js').ViewerPhoto} ViewerPhoto */
/** @typedef {import('./report.js').ReportTarget} ReportTarget */

/**
 * @typedef {object} DetailsOptions
 * @property {() => Promise<google.maps.PlacesLibrary>} loadPlaces Loads the Places library on first use.
 * @property {number} noteMaxChars
 * @property {() => {season: number, isCurrent: boolean}} season
 * @property {() => void} onClose Called when the visitor closes the card or panel.
 * @property {(target: ReportTarget) => void} onReport
 * @property {(display: DisplaySummary) => void} onChanged Called after a note is added.
 * @property {PhotoUploads} uploads The visitor's uploads on this page.
 * @property {(path: string) => string | null} photoUrl Resolves a photo path from the API.
 * @property {PhotoViewer} viewer Shows a photo larger.
 */

/**
 * A short local date for a note.
 * @param {string} iso
 * @returns {string}
 */
function noteDate(iso) {
  return new Date(iso).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' });
}

export class DisplayDetailsView {
  /** @param {DetailsOptions} options */
  constructor(options) {
    this.options = options;
    this.card = byId('card', HTMLElement);
    this.panel = byId('panel', HTMLElement);
    this.panelBody = byId('panel-body', HTMLElement);
    this.panelTitle = byId('panel-title', HTMLElement);
    /** @type {DisplaySummary | null} */
    this.current = null;
    /** Ignores responses for a display that is no longer open. */
    this.requestToken = 0;
    /** The list of the visitor's uploads in the open panel, if any. @type {HTMLUListElement | null} */
    this.uploadList = null;
    /** The open panel's approved photos, replaced when a poll finds new ones. @type {HTMLElement | null} */
    this.galleryNode = null;
    /** The next look for approvals, while one is due. @type {number | null} */
    this.pollTimer = null;
    byId('panel-close', HTMLButtonElement).addEventListener('click', () => this.options.onClose());
    this.panel.addEventListener('keydown', (event) => {
      if (event.key === 'Escape') {
        this.options.onClose();
      }
    });
  }

  /** @returns {number} Height of the card, so the map can keep the marker above it. */
  cardHeight() {
    return this.card.hidden ? 0 : this.card.getBoundingClientRect().height;
  }

  /**
   * Show the small card for a display.
   * @param {DisplaySummary} display
   */
  showCard(display) {
    this.current = display;
    this.panel.hidden = true;
    const directions = el('a', {
      className: 'button button--primary',
      text: 'Directions',
      attrs: {
        href: directionsUrl(display.lat, display.lng, display.placeId, 'driving'),
        target: '_blank',
        rel: 'noopener',
      },
    });
    const more = el('button', { className: 'button', text: 'Details', attrs: { type: 'button' } });
    more.addEventListener('click', () => this.openPanel(display));
    const close = el('button', {
      className: 'icon-button card__close',
      text: '×',
      attrs: { type: 'button', 'aria-label': 'Close' },
    });
    close.addEventListener('click', () => this.options.onClose());
    // No aria-label: the summary itself is the button's name, so screen readers read the description.
    const summary = el('button', {
      className: 'card__summary',
      text: display.summary ?? NO_SUMMARY,
      attrs: { type: 'button' },
    });
    summary.addEventListener('click', () => this.openPanel(display));
    const meta = [notesLabel(display.noteCount), photosLabel(display.photoCount)].filter(Boolean).join(' · ');
    /** @type {HTMLElement[]} */
    const children = [close];
    const thumb = display.thumbUrl ? this.options.photoUrl(display.thumbUrl) : null;
    if (thumb) {
      // Decorative: the summary next to it is the first photo's caption.
      const image = el('img', { className: 'card__thumb', attrs: { src: thumb, alt: '', loading: 'lazy' } });
      image.addEventListener('click', () => this.openPanel(display));
      children.push(image);
    }
    children.push(
      summary,
      el('p', { className: 'card__meta', text: meta }),
      el('div', { className: 'card__actions' }, [directions, more]),
    );
    this.card.replaceChildren(...children);
    this.card.hidden = false;
  }

  /**
   * Open the full panel and load the display's notes and address.
   * @param {DisplaySummary} display
   */
  async openPanel(display) {
    this.current = display;
    this.card.hidden = true;
    this.panel.hidden = false;
    this.panelTitle.textContent = 'Holiday lights';
    this.uploadList = null;
    this.galleryNode = null;
    this.stopPolling();
    this.panelBody.replaceChildren(el('p', { className: 'muted', text: 'Loading…' }));
    byId('panel-close', HTMLButtonElement).focus();
    const token = ++this.requestToken;
    const { season } = this.options.season();
    try {
      const details = await api.getDisplay(display.placeId, season);
      if (token === this.requestToken) {
        this.options.uploads.settle(display.placeId, details.photos.map((photo) => photo.id));
        this.renderPanel(display, details);
        void this.loadAddress(display.placeId, token);
      }
    } catch (error) {
      if (token === this.requestToken) {
        const { message, reference } = describeError(error, 'Could not load this display.');
        this.panelBody.replaceChildren(el('p', { className: 'error', text: message }));
        if (reference) {
          this.panelBody.append(el('p', { className: 'muted', text: `Ref: ${reference}` }));
        }
      }
    }
  }

  /**
   * Fetch the address from Google for display only (never stored).
   * @param {string} placeId
   * @param {number} token
   */
  async loadAddress(placeId, token) {
    try {
      const places = await this.options.loadPlaces();
      const place = new places.Place({ id: placeId });
      await place.fetchFields({ fields: ADDRESS_FIELDS });
      if (token === this.requestToken && place.formattedAddress) {
        this.panelTitle.textContent = place.formattedAddress;
      }
    } catch (error) {
      log.warn('Address lookup failed', error);
    }
  }

  /**
   * @param {DisplaySummary} display
   * @param {Details} details
   */
  renderPanel(display, details) {
    const links = el('div', { className: 'panel__links' }, [
      el('a', {
        className: 'button button--primary',
        text: 'Driving directions',
        attrs: {
          href: directionsUrl(details.lat, details.lng, details.placeId, 'driving'),
          target: '_blank',
          rel: 'noopener',
        },
      }),
      el('a', {
        className: 'button',
        text: 'Walking',
        attrs: {
          href: directionsUrl(details.lat, details.lng, details.placeId, 'walking'),
          target: '_blank',
          rel: 'noopener',
        },
      }),
    ]);
    const notes = el('ul', { className: 'notes' });
    for (const note of details.notes) {
      notes.append(this.noteItem(display.placeId, note));
    }
    if (details.notes.length === 0) {
      notes.append(el('li', { className: 'muted', text: 'No notes yet.' }));
    }
    const report = el('button', {
      className: 'link-button',
      text: 'Report this display',
      attrs: { type: 'button' },
    });
    report.addEventListener('click', () => this.options.onReport({ placeId: display.placeId, type: 'display' }));

    const isCurrent = this.options.season().isCurrent;
    this.uploadList = el('ul', { className: 'uploads', attrs: { 'aria-label': 'Your photos' } });
    this.galleryNode = this.gallery(display.placeId, details.photos);
    /** @type {HTMLElement[]} */
    const children = [links, el('h3', { text: 'Photos' }), this.galleryNode];
    children.push(this.uploadList);
    if (isCurrent) {
      children.push(this.photoPicker(display));
    }
    children.push(el('h3', { text: 'Notes' }), notes);
    if (isCurrent) {
      children.push(this.noteForm(display, notes));
    }
    children.push(report);
    this.panelBody.replaceChildren(...children);
    this.renderUploads(display.placeId);
    this.schedulePoll();
  }

  /**
   * Approved photos, side by side to swipe through, each with its caption as alt text. Each is a button
   * that opens the viewer at that photo, with the others a step away.
   * @param {string} placeId
   * @param {Photo[]} photos
   * @returns {HTMLElement}
   */
  gallery(placeId, photos) {
    const items = [];
    /** @type {ViewerPhoto[]} */
    const shown = [];
    for (const photo of photos) {
      const src = this.options.photoUrl(photo.url);
      if (!src) {
        continue;
      }
      const alt = photo.caption ?? PHOTO_ALT;
      const index = shown.length;
      shown.push({ src, alt, caption: photo.caption ?? null });
      const open = el(
        'button',
        {
          className: 'photo__open',
          attrs: { type: 'button', 'aria-label': `View larger: ${alt}`, 'aria-haspopup': 'dialog' },
        },
        [el('img', { attrs: { src, alt, loading: 'lazy' } })],
      );
      open.addEventListener('click', () => this.options.viewer.open(shown, index, open));
      const report = el('button', {
        className: 'link-button link-button--small',
        text: 'Report',
        attrs: { type: 'button', 'aria-label': 'Report this photo' },
      });
      report.addEventListener('click', () => this.options.onReport({ placeId, type: 'photo', id: photo.id }));
      /** @type {Array<Node | string>} */
      const caption = photo.caption ? [photo.caption, ' · ', report] : [report];
      items.push(
        el('li', { className: 'photo' }, [
          el('figure', {}, [open, el('figcaption', { className: 'photo__caption' }, caption)]),
        ]),
      );
    }
    // The IDs shown, so a poll can tell whether anything changed.
    const ids = photos.map((photo) => photo.id).join(',');
    if (items.length === 0) {
      return el('p', { className: 'muted', text: 'No photos yet.', attrs: { 'data-ids': ids } });
    }
    return el('ul', { className: 'photos', attrs: { 'aria-label': 'Photos', 'data-ids': ids } }, items);
  }

  /** Look again for approvals in a few seconds, while any of the open panel's uploads is being checked. */
  schedulePoll() {
    if (this.pollTimer !== null || !this.current || this.panel.hidden) {
      return;
    }
    const { placeId } = this.current;
    if (!shouldPoll(this.options.uploads.forDisplay(placeId), Date.now(), POLL_WINDOW_MS)) {
      return;
    }
    this.pollTimer = window.setTimeout(() => {
      this.pollTimer = null;
      void this.poll(placeId);
    }, POLL_INTERVAL_MS);
  }

  stopPolling() {
    if (this.pollTimer !== null) {
      window.clearTimeout(this.pollTimer);
      this.pollTimer = null;
    }
  }

  /**
   * Fetch the display again: show newly approved photos and clear their "Checking…". Only the gallery is
   * replaced, and only if it changed, so a note being typed or the focus elsewhere in the panel is kept.
   * @param {string} placeId
   */
  async poll(placeId) {
    if (this.panel.hidden || this.current?.placeId !== placeId) {
      return;
    }
    // A hidden tab skips its turn; the window keeps running, so polling still ends.
    if (!document.hidden) {
      const token = this.requestToken;
      try {
        const details = await api.getDisplay(placeId, this.options.season().season);
        if (token !== this.requestToken) {
          return;
        }
        this.options.uploads.settle(placeId, details.photos.map((photo) => photo.id));
        const gallery = this.gallery(placeId, details.photos);
        if (this.galleryNode && this.galleryNode.dataset.ids !== gallery.dataset.ids) {
          this.galleryNode.replaceWith(gallery);
          this.galleryNode = gallery;
        }
        this.renderUploads(placeId);
      } catch (error) {
        log.warn('Looking for approved photos failed', error);
      }
    }
    this.schedulePoll();
    if (this.pollTimer === null) {
      // Polling is over: whatever is still being checked now says it isn't approved yet.
      this.renderUploads(placeId);
    }
  }

  /**
   * The "Add photos" button and its hidden file input.
   * @param {DisplaySummary} display
   * @returns {HTMLElement}
   */
  photoPicker(display) {
    const input = el('input', {
      className: 'visually-hidden',
      attrs: { type: 'file', accept: 'image/*', tabindex: '-1', 'aria-hidden': 'true' },
    });
    input.multiple = true;
    const button = el('button', { className: 'button', text: 'Add photos', attrs: { type: 'button' } });
    button.addEventListener('click', () => input.click());
    input.addEventListener('change', () => {
      const files = Array.from(input.files ?? []);
      input.value = '';
      if (files.length > 0) {
        void this.addPhotos(display, files);
      }
    });
    return el('div', { className: 'photo-picker' }, [button, input]);
  }

  /**
   * Upload pictures to a display, opening its panel to show the progress.
   * @param {DisplaySummary} display
   * @param {File[]} files
   */
  async addPhotos(display, files) {
    if (this.panel.hidden || this.current?.placeId !== display.placeId) {
      void this.openPanel(display);
    }
    try {
      const sent = await this.options.uploads.add(display.placeId, files);
      if (sent > 0) {
        toast(PHOTOS_SENT);
      }
    } catch (error) {
      const message = error instanceof PhotoError ? error.message : describeError(error, 'Could not add photos.').message;
      toast(message, { tone: 'error' });
    }
  }

  /**
   * Called by PhotoUploads whenever a display's uploads change.
   * @param {string} placeId
   */
  uploadsChanged(placeId) {
    if (!this.panel.hidden && this.current?.placeId === placeId) {
      this.renderUploads(placeId);
      this.schedulePoll();
    }
  }

  /**
   * Show the visitor's uploads. Progress arrives many times a second, so an element whose content is
   * unchanged stays in place and only its bar moves: rebuilding it would drop a keyboard user's focus.
   * @param {string} placeId
   */
  renderUploads(placeId) {
    const list = this.uploadList;
    if (!list) {
      return;
    }
    const uploads = this.options.uploads.forDisplay(placeId);
    const now = Date.now();
    /** @type {Map<string, HTMLElement>} */
    const existing = new Map();
    for (const child of Array.from(list.children)) {
      if (child instanceof HTMLElement && child.dataset.key) {
        existing.set(child.dataset.key, child);
      }
    }
    uploads.forEach((upload, index) => {
      const overdue = isOverdue(upload, now, POLL_WINDOW_MS);
      const old = existing.get(String(upload.key));
      /** @type {HTMLElement} */
      let item;
      if (old && old.dataset.signature === uploadSignature(upload, overdue)) {
        item = old;
        const progress = item.querySelector('progress');
        if (progress) {
          progress.value = Math.round(upload.progress * PERCENT);
        }
      } else {
        item = this.uploadItem(upload, overdue);
        old?.replaceWith(item);
      }
      const current = list.children.item(index);
      if (current !== item) {
        list.insertBefore(item, current);
      }
    });
    while (list.children.length > uploads.length) {
      list.lastElementChild?.remove();
    }
    list.hidden = uploads.length === 0;
  }

  /**
   * One of the visitor's uploads: its preview, where it is, and a retry button when it failed.
   * @param {PhotoUpload} upload
   * @param {boolean} overdue Still unapproved after polling ended.
   * @returns {HTMLLIElement}
   */
  uploadItem(upload, overdue) {
    /** @type {HTMLElement[]} */
    const children = [];
    if (upload.preview) {
      children.push(el('img', { className: 'upload__preview', attrs: { src: upload.preview, alt: '' } }));
    }
    const label = overdue ? NOT_APPROVED_YET : UPLOAD_STATUS[upload.status];
    const status = el('p', { className: 'upload__status', text: label });
    const details = el('div', { className: 'upload__details' }, [status]);
    if (upload.status === 'uploading') {
      const progress = el('progress', { attrs: { max: String(PERCENT), 'aria-label': 'Upload progress' } });
      progress.value = Math.round(upload.progress * PERCENT);
      details.append(progress);
    }
    if (upload.status === 'failed') {
      details.append(el('p', { className: 'error', text: upload.message ?? '' }));
      if (upload.retryable) {
        const retry = el('button', { className: 'link-button', text: 'Try again', attrs: { type: 'button' } });
        retry.addEventListener('click', () => void this.retryUpload(upload.key));
        details.append(retry);
      }
    }
    children.push(details);
    const attrs = { 'data-key': String(upload.key), 'data-signature': uploadSignature(upload, overdue) };
    return el('li', { className: `upload upload--${upload.status}`, attrs }, children);
  }

  /** @param {number} key */
  async retryUpload(key) {
    if (await this.options.uploads.retry(key)) {
      toast(PHOTOS_SENT);
    }
  }

  /**
   * @param {string} placeId
   * @param {Note} note
   * @returns {HTMLLIElement}
   */
  noteItem(placeId, note) {
    const report = el('button', {
      className: 'link-button link-button--small',
      text: 'Report',
      attrs: { type: 'button', 'aria-label': 'Report this note' },
    });
    report.addEventListener('click', () => this.options.onReport({ placeId, type: 'note', id: note.id }));
    return el('li', { className: 'note' }, [
      el('p', { className: 'note__text', text: note.text }),
      el('p', { className: 'note__meta' }, [noteDate(note.createdAt), ' · ', report]),
    ]);
  }

  /**
   * The "add a note" form.
   * @param {DisplaySummary} display
   * @param {HTMLUListElement} list
   * @returns {HTMLFormElement}
   */
  noteForm(display, list) {
    const max = this.options.noteMaxChars;
    const input = el('textarea', {
      attrs: { id: 'note-input', rows: '3', placeholder: 'What makes these lights special?' },
    });
    const counter = el('span', { className: 'counter', text: `${max} left`, attrs: { 'aria-live': 'polite' } });
    const submit = el('button', { className: 'button button--primary', text: 'Add note', attrs: { type: 'submit' } });
    // Why screening refused the note, under it, so it can be edited and sent again (PLAN 7.5).
    const rejected = el('p', { className: 'error', attrs: { id: 'note-error', role: 'alert' } });
    rejected.hidden = true;
    // Says the note is still being checked if the answer is slow (busy.js).
    const busyHint = el('p', { className: 'busy-hint', attrs: { role: 'status' } });
    input.setAttribute('aria-describedby', 'note-error');
    submit.disabled = true;
    input.addEventListener('input', () => {
      const left = charsLeft(input.value, max);
      counter.textContent = left >= 0 ? `${left} left` : `${-left} too many`;
      submit.disabled = left < 0 || normalizeText(input.value) === '';
      rejected.hidden = true;
    });
    const form = el('form', { className: 'note-form' }, [
      el('label', { text: 'Add a note', attrs: { for: 'note-input' } }),
      input,
      el('div', { className: 'note-form__row' }, [counter, submit]),
      busyHint,
      rejected,
    ]);
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      void this.submitNote(display, { input, submit, rejected, busyHint }, list);
    });
    return form;
  }

  /**
   * Send the note: a published one joins the list, a held one doesn't, and a rejected one stays in the box.
   * @param {DisplaySummary} display
   * @param {{input: HTMLTextAreaElement, submit: HTMLButtonElement, rejected: HTMLElement,
   *   busyHint: HTMLElement}} form
   * @param {HTMLUListElement} list
   */
  async submitNote(display, { input, submit, rejected, busyHint }, list) {
    submit.disabled = true;
    const idle = showBusy(submit, busyHint, busyText(true));
    try {
      const result = await api.addNote(display.placeId, normalizeText(input.value));
      input.value = '';
      if ('held' in result) {
        toast(NOTE_HELD);
        return;
      }
      const { note } = result;
      list.querySelector('.muted')?.remove();
      list.append(this.noteItem(display.placeId, note));
      const updated = { ...display, noteCount: display.noteCount + 1, summary: display.summary ?? note.text };
      this.current = updated;
      this.options.onChanged(updated);
      toast(NOTE_ADDED);
    } catch (error) {
      submit.disabled = false;
      if (isNoteRejected(error)) {
        rejected.textContent = error.message;
        rejected.hidden = false;
        input.focus();
        return;
      }
      const { message, reference } = describeError(error, 'Could not add the note.');
      toast(message, { tone: 'error', reference });
    } finally {
      idle();
    }
  }

  /** Hide the card and panel, and the viewer if one of the panel's photos is open in it. */
  hide() {
    this.options.viewer.close();
    this.requestToken += 1;
    this.current = null;
    this.uploadList = null;
    this.galleryNode = null;
    this.stopPolling();
    this.card.hidden = true;
    this.panel.hidden = true;
  }
}
