// The photo viewer (PLAN §5.4): a display's approved photos one at a time, whole and as large as the
// screen allows, with their captions. The previous and next buttons, the arrow keys and a sideways swipe
// move between them, wrapping round at the ends; Escape, the close button or a click outside the photo
// closes it, and the focus goes back to the photo that opened it.

import { byId, el } from './dom.js';

// A swipe moves to another photo once it has gone this far sideways, and further sideways than up or
// down, so a tap or a slip of the finger doesn't.
const SWIPE_MIN_PX = 50;

/**
 * @typedef {object} ViewerPhoto
 * @property {string} src The full-size photo.
 * @property {string} alt Its caption, or a general description without one.
 * @property {string | null} caption
 */

export class PhotoViewer {
  constructor() {
    this.dialog = byId('photo-viewer', HTMLDialogElement);
    this.figure = byId('viewer-figure', HTMLElement);
    this.image = byId('viewer-image', HTMLImageElement);
    this.caption = byId('viewer-caption', HTMLElement);
    this.count = byId('viewer-count', HTMLElement);
    this.prev = byId('viewer-prev', HTMLButtonElement);
    this.next = byId('viewer-next', HTMLButtonElement);
    this.closeButton = byId('viewer-close', HTMLButtonElement);
    /** @type {ViewerPhoto[]} */
    this.photos = [];
    this.index = 0;
    /** @type {HTMLElement | null} */
    this.returnFocus = null;
    /** Where a one-finger touch started, for swipes. @type {{x: number, y: number} | null} */
    this.touchStart = null;
    // On the document while the viewer is open: clicking the photo itself leaves nothing in the dialog
    // focused, and a listener on the dialog would then miss the arrow keys.
    // The dialog's close event, which removes this, comes a moment after it closes.
    /** @param {KeyboardEvent} event */
    this.onKey = (event) => {
      if (!this.dialog.open) {
        return;
      }
      if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
        event.preventDefault();
        this.step(event.key === 'ArrowLeft' ? -1 : 1);
      }
    };

    this.closeButton.addEventListener('click', () => this.close());
    this.prev.addEventListener('click', () => this.step(-1));
    this.next.addEventListener('click', () => this.step(1));
    // The dark space around the photo is the dialog itself, or the figure where it is wider than the photo.
    this.dialog.addEventListener('click', (event) => {
      if (event.target === this.dialog || event.target === this.figure) {
        this.close();
      }
    });
    this.dialog.addEventListener('touchstart', (event) => this.onTouchStart(event), { passive: true });
    this.dialog.addEventListener('touchend', (event) => this.onTouchEnd(event));
    // Escape and a phone's back gesture close the dialog without calling close().
    this.dialog.addEventListener('close', () => {
      document.removeEventListener('keydown', this.onKey);
      this.returnFocus?.focus();
      this.returnFocus = null;
    });
  }

  /**
   * Show the photos, starting at one of them.
   * @param {ViewerPhoto[]} photos
   * @param {number} index The one to show first.
   * @param {HTMLElement} returnFocus Focused again when the viewer closes.
   */
  open(photos, index, returnFocus) {
    if (photos.length === 0) {
      return;
    }
    this.photos = photos;
    this.returnFocus = returnFocus;
    const several = photos.length > 1;
    this.prev.hidden = !several;
    this.next.hidden = !several;
    this.show(index);
    if (!this.dialog.open) {
      this.dialog.showModal();
      document.addEventListener('keydown', this.onKey);
    }
    this.closeButton.focus();
  }

  /** Close the viewer if it is open, e.g. when the panel it was opened from closes. */
  close() {
    if (this.dialog.open) {
      this.dialog.close();
    }
  }

  /**
   * Move to another photo, wrapping round at the ends, so no button is ever disabled under the focus.
   * @param {number} delta -1 for the previous photo, 1 for the next.
   */
  step(delta) {
    const count = this.photos.length;
    if (count > 1) {
      this.show((this.index + delta + count) % count);
    }
  }

  /**
   * Show one photo. A new image each time: changing the old one's src would keep showing the last photo,
   * under the new caption, until the new one had loaded.
   * @param {number} index
   */
  show(index) {
    this.index = Math.min(Math.max(index, 0), this.photos.length - 1);
    const photo = this.photos[this.index];
    const image = el('img', { className: 'viewer__image', attrs: { src: photo.src, alt: photo.alt } });
    this.image.replaceWith(image);
    this.image = image;
    this.caption.textContent = photo.caption ?? '';
    this.count.textContent = this.photos.length > 1 ? `${this.index + 1} of ${this.photos.length}` : '';
  }

  /** @param {TouchEvent} event */
  onTouchStart(event) {
    const touch = event.touches.length === 1 ? event.touches[0] : null;
    this.touchStart = touch ? { x: touch.clientX, y: touch.clientY } : null;
  }

  /** @param {TouchEvent} event */
  onTouchEnd(event) {
    const start = this.touchStart;
    const touch = event.changedTouches[0];
    this.touchStart = null;
    // Zoomed in, a sideways drag looks around the photo rather than moving on.
    const zoomed = (window.visualViewport?.scale ?? 1) > 1;
    if (!start || !touch || zoomed) {
      return;
    }
    const dx = touch.clientX - start.x;
    const dy = touch.clientY - start.y;
    if (Math.abs(dx) >= SWIPE_MIN_PX && Math.abs(dx) > Math.abs(dy)) {
      // A swipe to the left brings in the next photo, from the right.
      this.step(dx < 0 ? 1 : -1);
    }
  }
}
