// URLs the page builds: directions hand-off to Google Maps and shareable display links.

const DIRECTIONS_URL = 'https://www.google.com/maps/dir/';

/** @typedef {'driving' | 'walking'} TravelMode */

/**
 * Google Maps directions to a display (Maps URLs "dir" action).
 * @param {number} lat
 * @param {number} lng
 * @param {string} placeId
 * @param {TravelMode} travelMode
 * @returns {string}
 */
export function directionsUrl(lat, lng, placeId, travelMode) {
  const url = new URL(DIRECTIONS_URL);
  url.searchParams.set('api', '1');
  url.searchParams.set('destination', `${lat},${lng}`);
  url.searchParams.set('destination_place_id', placeId);
  url.searchParams.set('travelmode', travelMode);
  return url.toString();
}

/**
 * Where a photo is served. The API returns site paths ("/photos/…") on the CloudFront distribution that
 * also serves the API, so they resolve against the API's origin: the page's own origin when deployed, the
 * dev distribution when the page runs on localhost.
 * @param {string} path A site path from the API.
 * @param {string} apiBase config.apiBase, e.g. "/api" or "https://d123.cloudfront.net/api".
 * @param {string} pageUrl Current location.href.
 * @returns {string | null} Null for anything but a site path, so no other host can be named.
 */
export function mediaUrl(path, apiBase, pageUrl) {
  if (!path.startsWith('/') || path.startsWith('//')) {
    return null;
  }
  return `${new URL(apiBase, pageUrl).origin}${path}`;
}

/**
 * The page URL with the selected display (?d=) and the season (?year=, only for past seasons).
 * @param {string} pageUrl Current location.href.
 * @param {string | null} placeId Null removes the selection.
 * @param {number} season
 * @param {number} currentSeason
 * @returns {string}
 */
export function pageUrlFor(pageUrl, placeId, season, currentSeason) {
  const url = new URL(pageUrl);
  if (placeId) {
    url.searchParams.set('d', placeId);
  } else {
    url.searchParams.delete('d');
  }
  if (season === currentSeason) {
    url.searchParams.delete('year');
  } else {
    url.searchParams.set('year', String(season));
  }
  return url.toString();
}
