// The "Report" dialog for a display or one of its notes or photos.

import { api, describeError } from './api.js';
import { byId, el } from './dom.js';
import { charsLeft, normalizeText } from './text.js';
import { toast } from './toast.js';

/** @typedef {{placeId: string, type: 'display' | 'note' | 'photo', id?: string}} ReportTarget */

/** @type {Record<ReportTarget['type'], string>} */
const TITLES = {
  display: 'Report this display',
  note: 'Report this note',
  photo: 'Report this photo',
};

// Labels for the reasons in shared/settings.json; an unknown reason falls back to its key.
/** @type {Record<string, string>} */
const REASON_LABELS = {
  my_home: 'This is my home — please remove it',
  inappropriate: 'Inappropriate or offensive',
  wrong_location: 'Wrong location',
  duplicate: 'Duplicate of another display',
  other: 'Something else',
};

export class ReportDialog {
  /**
   * @param {string[]} reasons
   * @param {number} detailsMaxChars
   */
  constructor(reasons, detailsMaxChars) {
    this.dialog = byId('report-dialog', HTMLDialogElement);
    this.form = byId('report-form', HTMLFormElement);
    this.details = byId('report-details', HTMLTextAreaElement);
    this.counter = byId('report-counter', HTMLElement);
    this.submit = byId('report-submit', HTMLButtonElement);
    this.detailsMaxChars = detailsMaxChars;
    /** @type {ReportTarget | null} */
    this.target = null;

    const options = byId('report-reasons', HTMLElement);
    options.replaceChildren(
      ...reasons.map((reason, index) => {
        const input = el('input', {
          attrs: { type: 'radio', name: 'reason', value: reason, id: `reason-${reason}` },
        });
        input.required = index === 0;
        return el('label', { className: 'radio', attrs: { for: `reason-${reason}` } }, [
          input,
          REASON_LABELS[reason] ?? reason,
        ]);
      }),
    );
    this.details.addEventListener('input', () => this.updateCounter());
    byId('report-cancel', HTMLButtonElement).addEventListener('click', () => this.dialog.close());
    this.form.addEventListener('submit', (event) => {
      event.preventDefault();
      void this.send();
    });
  }

  updateCounter() {
    const left = charsLeft(this.details.value, this.detailsMaxChars);
    this.counter.textContent = left >= 0 ? `${left} left` : `${-left} too many`;
    this.submit.disabled = left < 0;
  }

  /** @param {ReportTarget} target */
  open(target) {
    this.target = target;
    this.form.reset();
    this.updateCounter();
    byId('report-title', HTMLElement).textContent = TITLES[target.type];
    this.dialog.showModal();
  }

  async send() {
    const target = this.target;
    const reason = new FormData(this.form).get('reason');
    if (!target || typeof reason !== 'string') {
      return;
    }
    const details = normalizeText(this.details.value);
    this.submit.disabled = true;
    try {
      await api.report({
        placeId: target.placeId,
        target: target.type === 'display' ? { type: 'display' } : { type: target.type, id: target.id },
        reason,
        ...(details ? { details } : {}),
      });
      this.dialog.close();
      toast("Thanks — we'll take a look.");
    } catch (error) {
      const { message, reference } = describeError(error, 'Could not send the report.');
      toast(message, { tone: 'error', reference });
    } finally {
      this.submit.disabled = false;
    }
  }
}
