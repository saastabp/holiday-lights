// The map and its markers. Markers are keyed by place ID, so a refresh updates them instead of adding
// duplicates (a defect of the old app).

import { el } from './dom.js';

const MARKER_ICON = '/images/tree.svg';
const MARKER_WIDTH = '28';
const MARKER_HEIGHT = '35';
const SELECTED_CLASS = 'marker--selected';
const DEFAULT_TITLE = 'Holiday lights';
const FOCUS_ZOOM = 16;

/** @typedef {import('./api.js').DisplaySummary} DisplaySummary */
/** @typedef {import('./config.js').Settings} Settings */
/** @typedef {Awaited<ReturnType<typeof import('./maps-loader.js').importLibraries>>} Libraries */
/** @typedef {{marker: google.maps.marker.AdvancedMarkerElement, display: DisplaySummary}} MarkerEntry */

/**
 * Marker tooltip and accessible name.
 * @param {DisplaySummary} display
 * @returns {string}
 */
function titleFor(display) {
  return display.summary ?? DEFAULT_TITLE;
}

export class MapView {
  /**
   * @param {HTMLElement} container
   * @param {Libraries} libs
   * @param {Settings} settings
   * @param {string} mapId
   * @param {(display: DisplaySummary) => void} onSelect
   */
  constructor(container, libs, settings, mapId, onSelect) {
    const { bounds, center, zoom } = settings.region;
    const pad = settings.map.panPaddingDegrees;
    this.libs = libs;
    this.onSelect = onSelect;
    this.map = new libs.maps.Map(container, {
      mapId,
      center,
      zoom,
      colorScheme: libs.core.ColorScheme[settings.map.colorScheme],
      restriction: {
        latLngBounds: {
          south: bounds.south - pad,
          west: bounds.west - pad,
          north: bounds.north + pad,
          east: bounds.east + pad,
        },
        strictBounds: false,
      },
      clickableIcons: false,
      gestureHandling: 'greedy',
      disableDefaultUI: true,
      zoomControl: true,
      // Middle of the right edge, clear of the "+ Add lights" button at the bottom right.
      zoomControlOptions: { position: libs.core.ControlPosition.INLINE_END_BLOCK_CENTER },
    });
    /** @type {Map<string, MarkerEntry>} */
    this.markers = new Map();
    /** Displays added on this page, kept until the (briefly cached) list includes them. @type {Map<string, DisplaySummary>} */
    this.pending = new Map();
    /** @type {string | null} */
    this.selectedId = null;
    /** @type {google.maps.marker.AdvancedMarkerElement | null} */
    this.preview = null;
  }

  /**
   * Show exactly these displays (plus any added here that the list doesn't have yet).
   * @param {DisplaySummary[]} displays
   */
  render(displays) {
    /** @type {Map<string, DisplaySummary>} */
    const incoming = new Map(displays.map((display) => [display.placeId, display]));
    for (const placeId of incoming.keys()) {
      this.pending.delete(placeId);
    }
    for (const [placeId, display] of this.pending) {
      incoming.set(placeId, display);
    }
    for (const [placeId, entry] of this.markers) {
      if (!incoming.has(placeId)) {
        entry.marker.map = null;
        this.markers.delete(placeId);
      }
    }
    for (const display of incoming.values()) {
      this.upsert(display);
    }
  }

  /**
   * Add or update one display, e.g. right after it was added on this page.
   * @param {DisplaySummary} display
   * @param {{pending?: boolean}} [options] Pending displays survive renders until the list has them.
   */
  upsert(display, options = {}) {
    if (options.pending) {
      this.pending.set(display.placeId, display);
    }
    const existing = this.markers.get(display.placeId);
    if (existing) {
      existing.display = display;
      existing.marker.title = titleFor(display);
      return;
    }
    this.markers.set(display.placeId, { marker: this.createMarker(display), display });
    if (display.placeId === this.selectedId) {
      this.highlight(display.placeId, true);
    }
  }

  /**
   * @param {DisplaySummary} display
   * @returns {google.maps.marker.AdvancedMarkerElement}
   */
  createMarker(display) {
    const icon = el('img', {
      attrs: { src: MARKER_ICON, alt: '', width: MARKER_WIDTH, height: MARKER_HEIGHT, draggable: 'false' },
    });
    const marker = new this.libs.marker.AdvancedMarkerElement({
      map: this.map,
      position: { lat: display.lat, lng: display.lng },
      content: el('div', { className: 'marker' }, [icon]),
      title: titleFor(display),
      gmpClickable: true,
    });
    marker.addEventListener('gmp-click', () => {
      const entry = this.markers.get(display.placeId);
      if (entry) {
        this.onSelect(entry.display);
      }
    });
    return marker;
  }

  /**
   * @param {string} placeId
   * @returns {DisplaySummary | undefined}
   */
  find(placeId) {
    return this.markers.get(placeId)?.display;
  }

  /**
   * @param {string} placeId
   * @param {boolean} on
   */
  highlight(placeId, on) {
    const content = this.markers.get(placeId)?.marker.content;
    if (content instanceof HTMLElement) {
      content.classList.toggle(SELECTED_CLASS, on);
    }
  }

  /**
   * Highlight a display and bring it into view above the card.
   * @param {string | null} placeId Null clears the selection.
   * @param {number} [bottomInsetPx] Height covered by the card at the bottom of the map.
   */
  select(placeId, bottomInsetPx = 0) {
    if (this.selectedId) {
      this.highlight(this.selectedId, false);
    }
    this.selectedId = placeId;
    if (!placeId) {
      return;
    }
    this.highlight(placeId, true);
    const display = this.find(placeId);
    if (display) {
      this.map.panTo({ lat: display.lat, lng: display.lng });
      if (bottomInsetPx > 0) {
        this.map.panBy(0, Math.round(bottomInsetPx / 2));
      }
    }
  }

  /**
   * Show a preview pin where a new display would go.
   * @param {number} lat
   * @param {number} lng
   */
  showPreview(lat, lng) {
    this.clearPreview();
    this.preview = new this.libs.marker.AdvancedMarkerElement({
      map: this.map,
      position: { lat, lng },
      content: el('div', { className: 'marker marker--preview' }, [
        el('img', { attrs: { src: MARKER_ICON, alt: '', width: MARKER_WIDTH, height: MARKER_HEIGHT } }),
      ]),
      title: 'New display',
    });
    this.map.panTo({ lat, lng });
    this.map.setZoom(FOCUS_ZOOM);
  }

  clearPreview() {
    if (this.preview) {
      this.preview.map = null;
      this.preview = null;
    }
  }
}
