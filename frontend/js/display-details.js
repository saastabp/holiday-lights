// Card and panel for a selected display (PLAN §5.4). The card appears instantly from the list data; the
// panel loads the notes from the API and the address live from Google (addresses are never stored).

import { api, describeError } from './api.js';
import { byId, el } from './dom.js';
import { directionsUrl } from './links.js';
import { log } from './log.js';
import { charsLeft, normalizeText } from './text.js';
import { toast } from './toast.js';

const NO_SUMMARY = 'No description yet.';
const ADDRESS_FIELDS = ['formattedAddress'];

/** @typedef {import('./api.js').DisplaySummary} DisplaySummary */
/** @typedef {import('./api.js').DisplayDetails} Details */
/** @typedef {import('./api.js').Note} Note */
/** @typedef {import('./report.js').ReportTarget} ReportTarget */

/**
 * @typedef {object} DetailsOptions
 * @property {google.maps.PlacesLibrary} places
 * @property {number} noteMaxChars
 * @property {() => {season: number, isCurrent: boolean}} season
 * @property {() => void} onClose Called when the visitor closes the card or panel.
 * @property {(target: ReportTarget) => void} onReport
 * @property {(display: DisplaySummary) => void} onChanged Called after a note is added.
 */

/**
 * "3 notes" / "1 note" / "No notes yet".
 * @param {number} count
 * @returns {string}
 */
function notesLabel(count) {
  if (count === 0) {
    return 'No notes yet';
  }
  return count === 1 ? '1 note' : `${count} notes`;
}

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
    this.card.replaceChildren(
      close,
      summary,
      el('p', { className: 'card__meta', text: notesLabel(display.noteCount) }),
      el('div', { className: 'card__actions' }, [directions, more]),
    );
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
    this.panelBody.replaceChildren(el('p', { className: 'muted', text: 'Loading…' }));
    byId('panel-close', HTMLButtonElement).focus();
    const token = ++this.requestToken;
    const { season } = this.options.season();
    try {
      const details = await api.getDisplay(display.placeId, season);
      if (token === this.requestToken) {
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
      const place = new this.options.places.Place({ id: placeId });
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

    /** @type {HTMLElement[]} */
    const children = [links, el('h3', { text: 'Notes' }), notes];
    if (this.options.season().isCurrent) {
      children.push(this.noteForm(display, notes));
    }
    children.push(report);
    this.panelBody.replaceChildren(...children);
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
    submit.disabled = true;
    input.addEventListener('input', () => {
      const left = charsLeft(input.value, max);
      counter.textContent = left >= 0 ? `${left} left` : `${-left} too many`;
      submit.disabled = left < 0 || normalizeText(input.value) === '';
    });
    const form = el('form', { className: 'note-form' }, [
      el('label', { text: 'Add a note', attrs: { for: 'note-input' } }),
      input,
      el('div', { className: 'note-form__row' }, [counter, submit]),
    ]);
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      void this.submitNote(display, input, submit, list);
    });
    return form;
  }

  /**
   * @param {DisplaySummary} display
   * @param {HTMLTextAreaElement} input
   * @param {HTMLButtonElement} submit
   * @param {HTMLUListElement} list
   */
  async submitNote(display, input, submit, list) {
    submit.disabled = true;
    try {
      const { note } = await api.addNote(display.placeId, normalizeText(input.value));
      list.querySelector('.muted')?.remove();
      list.append(this.noteItem(display.placeId, note));
      input.value = '';
      const updated = { ...display, noteCount: display.noteCount + 1, summary: display.summary ?? note.text };
      this.current = updated;
      this.options.onChanged(updated);
      toast('Mahalo! Your note was added.');
    } catch (error) {
      const { message, reference } = describeError(error, 'Could not add the note.');
      toast(message, { tone: 'error', reference });
      submit.disabled = false;
    }
  }

  /** Hide the card and panel. */
  hide() {
    this.requestToken += 1;
    this.current = null;
    this.card.hidden = true;
    this.panel.hidden = true;
  }
}
