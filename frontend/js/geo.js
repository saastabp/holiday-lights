// Region bounds checks (the server checks again; this only saves a round trip).

/** @typedef {import('./config.js').Bounds} Bounds */

/**
 * Whether a point is inside a box (edges included).
 * @param {Bounds} bounds
 * @param {number} lat
 * @param {number} lng
 * @returns {boolean}
 */
export function contains(bounds, lat, lng) {
  return bounds.south <= lat && lat <= bounds.north && bounds.west <= lng && lng <= bounds.east;
}
