// The info panel: intro, donate link, credit, and the season picker. Opens by itself on the first visit.

import { byId, el } from './dom.js';
import { seasonLabel, seasonRange } from './season.js';

const SEEN_KEY = 'holiday-lights:info-seen';

/**
 * Whether storage is usable (Safari private mode and some settings throw).
 * @returns {Storage | null}
 */
function storage() {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

export class InfoPanel {
  /**
   * @param {{first: number, current: number, viewing: number}} seasons
   * @param {(season: number) => void} onSeasonChange
   */
  constructor(seasons, onSeasonChange) {
    this.dialog = byId('info-dialog', HTMLDialogElement);
    const picker = byId('season-select', HTMLSelectElement);
    picker.replaceChildren(
      ...seasonRange(seasons.first, seasons.current).map((season) =>
        el('option', {
          text: season === seasons.current ? `${seasonLabel(season)} (this season)` : seasonLabel(season),
          attrs: { value: String(season) },
        }),
      ),
    );
    picker.value = String(seasons.viewing);
    picker.disabled = seasons.first === seasons.current;
    picker.addEventListener('change', () => {
      onSeasonChange(Number(picker.value));
      this.dialog.close();
    });
    byId('info-close', HTMLButtonElement).addEventListener('click', () => this.dialog.close());
    this.dialog.addEventListener('close', () => storage()?.setItem(SEEN_KEY, '1'));
  }

  open() {
    this.dialog.showModal();
  }

  /** Open on a visitor's first visit. */
  openIfFirstVisit() {
    if (storage()?.getItem(SEEN_KEY) !== '1') {
      this.open();
    }
  }
}
