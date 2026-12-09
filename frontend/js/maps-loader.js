// Loads the Maps JavaScript API with a script tag (no inline script, so the CSP needs no 'unsafe-inline'),
// then hands out libraries through google.maps.importLibrary.

const MAPS_SRC = 'https://maps.googleapis.com/maps/api/js';
const MAPS_VERSION = 'weekly';
const READY_CALLBACK = '__holidayLightsMapsReady';
// Google calls this global when the key is refused (wrong referrer, API not allowed, cap reached).
const AUTH_FAILURE_CALLBACK = 'gm_authFailure';

/** @type {Promise<void> | null} */
let loading = null;

/**
 * Define a global function that Google's script calls.
 * @param {string} name
 * @param {() => void} fn
 */
function defineGlobal(name, fn) {
  Object.defineProperty(window, name, { value: fn, configurable: true, writable: true });
}

/**
 * Load the Maps JavaScript API once.
 * @param {string} key Browser key (website-restricted).
 * @param {() => void} onAuthFailure Called if Google refuses the key.
 * @returns {Promise<void>}
 */
export function loadMaps(key, onAuthFailure) {
  if (!loading) {
    loading = new Promise((resolve, reject) => {
      const url = new URL(MAPS_SRC);
      url.searchParams.set('key', key);
      url.searchParams.set('v', MAPS_VERSION);
      url.searchParams.set('loading', 'async');
      url.searchParams.set('callback', READY_CALLBACK);
      defineGlobal(READY_CALLBACK, () => resolve());
      defineGlobal(AUTH_FAILURE_CALLBACK, onAuthFailure);
      const script = document.createElement('script');
      script.src = url.toString();
      script.async = true;
      script.addEventListener('error', () => reject(new Error('Google Maps failed to load')));
      document.head.append(script);
    });
  }
  return loading;
}

/**
 * Import the Maps libraries the map needs to draw. Places is not among them: it is the largest, and only
 * the add sheet and the details panel use it, so it loads on first use (see loadPlaces).
 * @returns {Promise<{core: google.maps.CoreLibrary, maps: google.maps.MapsLibrary,
 *   marker: google.maps.MarkerLibrary}>}
 */
export async function importLibraries() {
  const [core, maps, marker] = await Promise.all([
    google.maps.importLibrary('core'),
    google.maps.importLibrary('maps'),
    google.maps.importLibrary('marker'),
  ]);
  return { core, maps, marker };
}

/**
 * Load the Places library; after the first call it resolves at once. Call only after loadMaps resolves.
 * @returns {Promise<google.maps.PlacesLibrary>}
 */
export function loadPlaces() {
  return google.maps.importLibrary('places');
}
