// Startup and wiring only: read the URL, load Google Maps, draw the season's displays, keep them fresh,
// and connect the card/panel, the add sheet, the info panel, the report dialog and the photo viewer.

import { AddFlow } from './add-display.js';
import { api, describeError } from './api.js';
import { config } from './config.js';
import { DisplayDetailsView } from './display-details.js';
import { byId } from './dom.js';
import { InfoPanel } from './info-panel.js';
import { mediaUrl, pageUrlFor } from './links.js';
import { log } from './log.js';
import { importLibraries, loadMaps, loadPlaces } from './maps-loader.js';
import { MapView } from './map-view.js';
import { PhotoViewer } from './photo-viewer.js';
import { PhotoUploads } from './photos.js';
import { ReportDialog } from './report.js';
import { seasonFor, seasonLabel } from './season.js';
import { initToasts, toast } from './toast.js';

const MS_PER_SECOND = 1000;
const SEASON_PATTERN = /^\d{4}$/;

/** @typedef {import('./api.js').DisplaySummary} DisplaySummary */

/**
 * The season in ?year=, if it is a valid past or current season.
 * @param {URLSearchParams} params
 * @param {number} first
 * @param {number} current
 * @returns {number}
 */
function seasonFromUrl(params, first, current) {
  const value = params.get('year') ?? '';
  const season = SEASON_PATTERN.test(value) ? Number(value) : current;
  return season >= first && season <= current ? season : current;
}

async function main() {
  initToasts(byId('toasts', HTMLElement));
  const { settings } = config;
  const currentSeason = seasonFor(new Date(), settings.season.timezone, settings.season.startMonth);
  const params = new URL(window.location.href).searchParams;
  const season = seasonFromUrl(params, settings.season.firstSeason, currentSeason);
  const isCurrent = season === currentSeason;
  byId('season-label', HTMLElement).textContent = isCurrent ? '' : `${seasonLabel(season)} season`;

  const info = new InfoPanel({ first: settings.season.firstSeason, current: currentSeason, viewing: season }, (s) => {
    window.location.assign(pageUrlFor(window.location.href, null, s, currentSeason));
  });
  const infoButton = byId('info-button', HTMLButtonElement);
  infoButton.addEventListener('click', () => info.open());
  info.openIfFirstVisit();

  await loadMaps(config.mapsKey, () => {
    toast('The map could not load. Please try again later.', { tone: 'error' });
  });
  const libs = await importLibraries();

  /** Whether the open display was pushed onto history (so closing can go back). */
  let pushedSelection = false;

  // The views call back into each other, so the callbacks below refer to views declared further down;
  // none of them runs before all are built.
  const report = new ReportDialog(settings.reports.reasons, settings.limits.reportDetailsMaxChars);
  const { limits } = settings;
  const uploads = new PhotoUploads(
    {
      contentType: limits.photoContentType,
      minBytes: limits.photoMinBytes,
      maxBytes: limits.photoMaxBytes,
      maxEdgePx: limits.photoMaxEdgePx,
      perRequest: limits.photosPerRequest,
    },
    (placeId) => details.uploadsChanged(placeId),
  );
  const details = new DisplayDetailsView({
    loadPlaces,
    noteMaxChars: limits.noteMaxChars,
    season: () => ({ season, isCurrent }),
    onClose: () => closeSelection(),
    onReport: (target) => report.open(target),
    onChanged: (display) => mapView.upsert(display, { pending: true }),
    uploads,
    photoUrl: (path) => mediaUrl(path, config.apiBase, window.location.href),
    viewer: new PhotoViewer(),
  });
  const mapView = new MapView(byId('map', HTMLElement), libs, settings, config.mapId, (display) => select(display));

  /**
   * Select a display: card, highlight and ?d= in the URL.
   * @param {DisplaySummary} display
   * @param {{push?: boolean}} [options]
   */
  const select = (display, options = { push: true }) => {
    details.showCard(display);
    mapView.select(display.placeId, details.cardHeight());
    if (options.push) {
      const url = pageUrlFor(window.location.href, display.placeId, season, currentSeason);
      if (pushedSelection) {
        history.replaceState({ d: display.placeId }, '', url);
      } else {
        history.pushState({ d: display.placeId }, '', url);
        pushedSelection = true;
      }
    }
  };

  const closeSelection = () => {
    details.hide();
    mapView.select(null);
    if (pushedSelection) {
      pushedSelection = false;
      history.back();
    } else {
      history.replaceState(null, '', pageUrlFor(window.location.href, null, season, currentSeason));
    }
  };

  const addButton = byId('add-button', HTMLButtonElement);
  if (isCurrent) {
    const addFlow = new AddFlow({
      loadPlaces,
      settings,
      mapView,
      onAdded: (result, photos) => {
        mapView.upsert(result.display, { pending: true });
        const display = mapView.find(result.display.placeId) ?? result.display;
        select(display);
        if (photos.length > 0) {
          void details.addPhotos(display, photos);
        }
      },
      onShowExisting: (display) => {
        // It may have been added since the last refresh, so make sure it has a marker.
        if (!mapView.find(display.placeId)) {
          mapView.upsert(display, { pending: true });
        }
        select(mapView.find(display.placeId) ?? display);
      },
    });
    addButton.addEventListener('click', () => {
      details.hide();
      addFlow.open(addButton);
    });
  } else {
    addButton.hidden = true;
  }

  window.addEventListener('popstate', () => {
    pushedSelection = false;
    const placeId = new URL(window.location.href).searchParams.get('d');
    const display = placeId ? mapView.find(placeId) : undefined;
    if (display) {
      select(display, { push: false });
    } else {
      details.hide();
      mapView.select(null);
    }
  });

  const refresh = async () => {
    try {
      const { displays } = await api.listDisplays(season);
      mapView.render(displays);
    } catch (error) {
      const { message, reference } = describeError(error, 'Could not load the displays.');
      toast(message, { tone: 'error', reference });
    }
  };

  await refresh();
  const linked = params.get('d');
  const linkedDisplay = linked ? mapView.find(linked) : undefined;
  if (linkedDisplay) {
    select(linkedDisplay, { push: false });
  }

  // Past seasons don't change; the current one refreshes while the tab is visible.
  if (isCurrent) {
    setInterval(() => {
      if (document.visibilityState === 'visible') {
        void refresh();
      }
    }, settings.map.refreshSeconds * MS_PER_SECOND);
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'visible') {
        void refresh();
      }
    });
  }
}

main().catch((error) => {
  log.error('Startup failed', error);
  toast('Something went wrong loading the map. Please reload the page.', { tone: 'error' });
});
