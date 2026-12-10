// The "Add lights" sheet (PLAN §5.3): type an address with suggestions, or use the current location; pick
// from "Did you mean…?" when the match is loose; confirm with a preview pin; add an optional note and
// photos, chosen one or more at a time into a list. The photos are uploaded after the display is saved,
// with their progress in its panel.

import { api, describeError, isNoteRejected } from './api.js';
import { showBusy } from './busy.js';
import { byId, el } from './dom.js';
import { addedMessage, busyText, distanceLabel, notesLabel, picksHint } from './format.js';
import { contains } from './geo.js';
import { log } from './log.js';
import { addPicks } from './photo-picks.js';
import { charsLeft, normalizeText } from './text.js';
import { toast } from './toast.js';

const SUGGEST_DELAY_MS = 250;
const MIN_SUGGEST_CHARS = 3;
const MAX_SUGGESTIONS = 5;
const GEOLOCATION_TIMEOUT_MS = 10000;
const LANGUAGE = 'en';

/** @typedef {import('./api.js').Candidate} Candidate */
/** @typedef {import('./api.js').AddResult} AddResult */
/** @typedef {import('./api.js').DisplaySummary} DisplaySummary */
/** @typedef {import('./api.js').NearbyDisplay} NearbyDisplay */
/** @typedef {import('./config.js').Settings} Settings */
/** @typedef {import('./map-view.js').MapView} MapView */
/** @typedef {'find' | 'choose' | 'confirm'} Step */

/**
 * @typedef {object} AddFlowOptions
 * @property {() => Promise<google.maps.PlacesLibrary>} loadPlaces Loads the Places library on first use.
 * @property {Settings} settings
 * @property {MapView} mapView
 * @property {(result: AddResult, photos: File[]) => void} onAdded Gets the photos to upload, if any.
 * @property {(display: DisplaySummary) => void} onShowExisting The visitor says a nearby display is theirs.
 */

export class AddFlow {
  /** @param {AddFlowOptions} options */
  constructor(options) {
    this.options = options;
    this.sheet = byId('add-sheet', HTMLDialogElement);
    this.input = byId('address-input', HTMLInputElement);
    this.suggestions = byId('suggestions', HTMLUListElement);
    this.choices = byId('choices', HTMLUListElement);
    this.message = byId('add-message', HTMLElement);
    this.note = byId('add-note', HTMLTextAreaElement);
    this.noteError = byId('add-note-error', HTMLElement);
    this.counter = byId('add-counter', HTMLElement);
    this.photos = byId('add-photos', HTMLInputElement);
    this.photosButton = byId('add-photos-button', HTMLButtonElement);
    this.pickList = byId('add-photo-list', HTMLUListElement);
    this.photosHint = byId('add-photos-hint', HTMLElement);
    this.submit = byId('confirm-submit', HTMLButtonElement);
    this.busyHint = byId('confirm-busy', HTMLElement);
    this.nearby = byId('confirm-nearby', HTMLElement);
    this.nearbyList = byId('nearby-list', HTMLUListElement);
    /** @type {Candidate | null} */
    this.chosen = null;
    /** @type {google.maps.places.AutocompleteSessionToken | null} */
    this.sessionToken = null;
    /** @type {ReturnType<typeof setTimeout> | undefined} */
    this.suggestTimer = undefined;
    /** Ignores suggestion responses that arrive after newer typing. */
    this.suggestToken = 0;
    /** @type {HTMLElement | null} */
    this.returnFocus = null;
    /** The photos chosen so far, in order (photo-picks.js). @type {File[]} */
    this.picks = [];
    /** Each listed photo's preview (an object URL), freed when it leaves the list. @type {Map<File, string>} */
    this.previews = new Map();
    /** Whether the limit left some of the last choice out. */
    this.overLimit = false;

    this.input.maxLength = options.settings.limits.addressMaxChars;
    this.input.addEventListener('input', () => this.scheduleSuggestions());
    this.input.addEventListener('keydown', (event) => this.onInputKey(event));
    byId('find-form', HTMLFormElement).addEventListener('submit', (event) => {
      event.preventDefault();
      void this.findTyped();
    });
    byId('locate-button', HTMLButtonElement).addEventListener('click', () => void this.useLocation());
    byId('choose-back', HTMLButtonElement).addEventListener('click', () => this.showStep('find'));
    byId('confirm-back', HTMLButtonElement).addEventListener('click', () => {
      this.options.mapView.clearPreview();
      this.showStep('find');
    });
    byId('confirm-form', HTMLFormElement).addEventListener('submit', (event) => {
      event.preventDefault();
      void this.save();
    });
    this.note.addEventListener('input', () => {
      this.showNoteError('');
      this.updateCounter();
    });
    this.photosButton.addEventListener('click', () => this.photos.click());
    this.photos.addEventListener('change', () => this.choosePhotos());
    byId('add-close', HTMLButtonElement).addEventListener('click', () => this.close());
    this.sheet.addEventListener('keydown', (event) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        this.close();
      }
    });
  }

  /** @param {HTMLElement | null} returnFocus Focused again when the sheet closes. */
  open(returnFocus) {
    this.returnFocus = returnFocus;
    this.chosen = null;
    this.input.value = '';
    this.note.value = '';
    this.clearPicks();
    this.hideSuggestions();
    // The first suggestions start a session. Load Places now, so it's ready by the time they've typed enough.
    this.sessionToken = null;
    this.options.loadPlaces().catch((error) => log.warn('Places failed to load', error));
    this.showStep('find');
    this.sheet.show();
    this.input.focus();
  }

  close() {
    clearTimeout(this.suggestTimer);
    this.options.mapView.clearPreview();
    // Frees the previews; a save has already handed the files on.
    this.clearPicks();
    this.sheet.close();
    this.returnFocus?.focus();
  }

  /** @param {Step} step */
  showStep(step) {
    byId('add-step-find', HTMLElement).hidden = step !== 'find';
    byId('add-step-choose', HTMLElement).hidden = step !== 'choose';
    byId('add-step-confirm', HTMLElement).hidden = step !== 'confirm';
    this.showMessage('');
    this.showNoteError('');
  }

  /**
   * @param {string} text Empty hides the message.
   * @param {string} [reference]
   */
  showMessage(text, reference) {
    this.message.textContent = reference ? `${text} (Ref: ${reference})` : text;
    this.message.hidden = text === '';
  }

  /**
   * Why the note can't be posted, under the note, so it can be edited and sent again.
   * @param {string} text Empty hides it.
   */
  showNoteError(text) {
    this.noteError.textContent = text;
    this.noteError.hidden = text === '';
  }

  /**
   * @param {boolean} busy
   */
  setBusy(busy) {
    this.sheet.setAttribute('aria-busy', String(busy));
    for (const button of this.sheet.querySelectorAll('button')) {
      if (button.id !== 'add-close') {
        button.disabled = busy;
      }
    }
    if (!busy) {
      this.updateCounter();
    }
  }

  // ---------------------------------------------------------------- suggestions while typing

  scheduleSuggestions() {
    clearTimeout(this.suggestTimer);
    this.suggestTimer = setTimeout(() => void this.loadSuggestions(), SUGGEST_DELAY_MS);
  }

  async loadSuggestions() {
    const text = normalizeText(this.input.value);
    const token = ++this.suggestToken;
    if (text.length < MIN_SUGGEST_CHARS) {
      this.hideSuggestions();
      return;
    }
    const { region } = this.options.settings;
    try {
      const places = await this.options.loadPlaces();
      this.sessionToken ??= new places.AutocompleteSessionToken();
      const { suggestions } = await places.AutocompleteSuggestion.fetchAutocompleteSuggestions({
        input: text,
        sessionToken: this.sessionToken,
        includedRegionCodes: [region.regionCode],
        locationRestriction: region.bounds,
        language: LANGUAGE,
      });
      if (token !== this.suggestToken) {
        return;
      }
      const predictions = suggestions
        .map((suggestion) => suggestion.placePrediction)
        .filter((prediction) => prediction !== null)
        .slice(0, MAX_SUGGESTIONS);
      this.renderSuggestions(predictions);
    } catch (error) {
      log.warn('Suggestions failed', error);
      this.hideSuggestions();
    }
  }

  /** @param {google.maps.places.PlacePrediction[]} predictions */
  renderSuggestions(predictions) {
    this.suggestions.replaceChildren(
      ...predictions.map((prediction) => {
        const option = el('button', {
          className: 'suggestion',
          text: prediction.text.toString(),
          attrs: { type: 'button', role: 'option' },
        });
        option.addEventListener('click', () => void this.pickPlace(prediction.placeId));
        option.addEventListener('keydown', (event) => this.onOptionKey(event, option));
        return el('li', { attrs: { role: 'presentation' } }, [option]);
      }),
    );
    const open = predictions.length > 0;
    this.suggestions.hidden = !open;
    this.input.setAttribute('aria-expanded', String(open));
  }

  hideSuggestions() {
    this.suggestions.replaceChildren();
    this.suggestions.hidden = true;
    this.input.setAttribute('aria-expanded', 'false');
  }

  /** @param {KeyboardEvent} event */
  onInputKey(event) {
    if (event.key === 'ArrowDown' && !this.suggestions.hidden) {
      event.preventDefault();
      this.suggestions.querySelector('button')?.focus();
    }
  }

  /**
   * Arrow keys move between suggestions; Escape returns to the input.
   * @param {KeyboardEvent} event
   * @param {HTMLButtonElement} option
   */
  onOptionKey(event, option) {
    const item = option.parentElement;
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      item?.nextElementSibling?.querySelector('button')?.focus();
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      const previous = item?.previousElementSibling?.querySelector('button');
      if (previous) {
        previous.focus();
      } else {
        this.input.focus();
      }
    } else if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      this.hideSuggestions();
      this.input.focus();
    }
  }

  // ---------------------------------------------------------------- lookups (the server resolves every location)

  /** @param {string} placeId A suggestion the visitor picked. */
  async pickPlace(placeId) {
    this.hideSuggestions();
    // A pick ends the autocomplete session; if they go back, their next suggestions start a new one.
    this.sessionToken = null;
    await this.lookup({ placeId }, 'Is this the place?');
  }

  async findTyped() {
    const address = normalizeText(this.input.value);
    if (!address) {
      this.showMessage('Type an address or cross streets, or use your location.');
      return;
    }
    this.hideSuggestions();
    await this.lookup({ address }, 'Did you mean…?');
  }

  async useLocation() {
    if (!('geolocation' in navigator)) {
      this.showMessage('This browser cannot share its location. Type the address instead.');
      return;
    }
    this.setBusy(true);
    /** @type {GeolocationPosition} */
    let position;
    try {
      position = await new Promise((resolve, reject) => {
        navigator.geolocation.getCurrentPosition(resolve, reject, {
          enableHighAccuracy: true,
          timeout: GEOLOCATION_TIMEOUT_MS,
        });
      });
    } catch {
      this.setBusy(false);
      this.showMessage('Could not get your location. Check location permission, or type the address.');
      return;
    }
    this.setBusy(false);
    const { latitude: lat, longitude: lng } = position.coords;
    const { region } = this.options.settings;
    if (!contains(region.bounds, lat, lng)) {
      this.showMessage(`You seem to be outside ${region.name}. Type the address of the lights instead.`);
      return;
    }
    await this.lookup({ lat, lng }, 'Which address is it?', { alwaysChoose: true });
  }

  /**
   * Ask the server to resolve a location, then confirm or offer choices.
   * @param {import('./api.js').GeocodeQuery} query
   * @param {string} chooseTitle
   * @param {{alwaysChoose?: boolean}} [options]
   */
  async lookup(query, chooseTitle, options = {}) {
    this.setBusy(true);
    try {
      const { candidates } = await api.geocode(query);
      this.setBusy(false);
      const exact = candidates.length === 1 && !candidates[0].partialMatch;
      if (exact && !options.alwaysChoose) {
        this.confirm(candidates[0]);
      } else {
        this.offerChoices(candidates, chooseTitle);
      }
    } catch (error) {
      this.setBusy(false);
      const { message, reference } = describeError(error, 'Could not look up that location.');
      this.showMessage(message, reference);
    }
  }

  /**
   * @param {Candidate[]} candidates
   * @param {string} title
   */
  offerChoices(candidates, title) {
    byId('choose-title', HTMLElement).textContent = title;
    this.choices.replaceChildren(
      ...candidates.map((candidate) => {
        const button = el('button', { className: 'choice', text: candidate.address, attrs: { type: 'button' } });
        button.addEventListener('click', () => this.confirm(candidate));
        return el('li', {}, [button]);
      }),
    );
    this.showStep('choose');
    this.choices.querySelector('button')?.focus();
  }

  // ---------------------------------------------------------------- confirm and save

  /** @param {Candidate} candidate */
  confirm(candidate) {
    this.chosen = candidate;
    byId('confirm-address', HTMLElement).textContent = candidate.address;
    this.options.mapView.showPreview(candidate.lat, candidate.lng);
    this.renderNearby(candidate.nearby ?? []);
    this.showStep('confirm');
    if (this.nearby.hidden) {
      this.note.focus();
    } else {
      this.nearbyList.querySelector('button')?.focus();
    }
  }

  /**
   * Offer the displays already on the map nearby, so the visitor can open one instead of adding a duplicate.
   * @param {NearbyDisplay[]} displays
   */
  renderNearby(displays) {
    this.nearbyList.replaceChildren(
      ...displays.map((display) => {
        const label = `${display.summary ?? notesLabel(display.noteCount)} · ${distanceLabel(display.distanceM)}`;
        const button = el('button', { className: 'choice', text: label, attrs: { type: 'button' } });
        button.addEventListener('click', () => {
          this.close();
          this.options.onShowExisting(display);
        });
        return el('li', {}, [button]);
      }),
    );
    this.nearby.hidden = displays.length === 0;
  }

  /**
   * Add the photos just chosen to the list. The input forgets them, so choosing again starts afresh and
   * a photo removed from the list can be chosen again.
   */
  choosePhotos() {
    const chosen = Array.from(this.photos.files ?? []);
    this.photos.value = '';
    if (chosen.length === 0) {
      return;
    }
    const { picks, overLimit } = addPicks(this.picks, chosen, this.options.settings.limits.photosPerRequest);
    this.picks = picks;
    this.overLimit = overLimit > 0;
    const hadFocus = document.activeElement === this.photosButton;
    this.renderPicks();
    // A full list disables "Add photos"; keep a keyboard user's focus, on the next step.
    if (hadFocus && this.photosButton.disabled) {
      this.submit.focus();
    }
  }

  /** @param {File} file */
  removePick(file) {
    this.picks = this.picks.filter((pick) => pick !== file);
    this.overLimit = false;
    this.renderPicks();
    // Its button is gone; "Add photos" is the nearest control left, and enabled now there's room.
    this.photosButton.focus();
  }

  clearPicks() {
    this.picks = [];
    this.overLimit = false;
    this.photos.value = '';
    this.renderPicks();
  }

  /** Show the listed photos, each with a preview and a Remove button, then the hint and buttons. */
  renderPicks() {
    for (const [file, url] of this.previews) {
      if (!this.picks.includes(file)) {
        URL.revokeObjectURL(url);
        this.previews.delete(file);
      }
    }
    this.pickList.replaceChildren(
      ...this.picks.map((file, index) => {
        let url = this.previews.get(file);
        if (!url) {
          url = URL.createObjectURL(file);
          this.previews.set(file, url);
        }
        const remove = el('button', {
          className: 'link-button',
          text: 'Remove',
          attrs: { type: 'button', 'aria-label': `Remove photo ${index + 1}` },
        });
        remove.addEventListener('click', () => this.removePick(file));
        // Decorative: the hint counts the photos and each Remove button names its own.
        return el('li', { className: 'pick' }, [
          el('img', { className: 'pick__preview', attrs: { src: url, alt: '' } }),
          remove,
        ]);
      }),
    );
    this.pickList.hidden = this.picks.length === 0;
    this.updateCounter();
  }

  /** The note's characters left, and the photos chosen against the per-request limit. */
  updateCounter() {
    const { noteMaxChars, photosPerRequest } = this.options.settings.limits;
    const left = charsLeft(this.note.value, noteMaxChars);
    this.counter.textContent = left >= 0 ? `${left} left` : `${-left} too many`;
    const hint = picksHint(this.picks.length, photosPerRequest, this.overLimit);
    this.photosHint.textContent = hint.text;
    this.photosHint.classList.toggle('error', hint.isError);
    this.photosButton.disabled = this.picks.length >= photosPerRequest;
    this.submit.disabled = left < 0;
  }

  async save() {
    if (!this.chosen) {
      return;
    }
    const note = normalizeText(this.note.value);
    this.setBusy(true);
    const idle = showBusy(this.submit, this.busyHint, busyText(note !== ''));
    try {
      const result = await api.addDisplay(this.chosen.placeId, note);
      const photos = [...this.picks];
      idle();
      this.setBusy(false);
      this.close();
      this.options.onAdded(result, photos);
      toast(addedMessage(result));
    } catch (error) {
      idle();
      this.setBusy(false);
      if (isNoteRejected(error)) {
        // Nothing was saved: the sheet stays open with the note, to be edited and sent again.
        this.showNoteError(error.message);
        this.note.focus();
        return;
      }
      const { message, reference } = describeError(error, 'Could not add the display.');
      this.showMessage(message, reference);
    }
  }
}
