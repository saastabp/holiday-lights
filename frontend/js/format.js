// Short labels shared by the card and the add sheet.

/**
 * "3 notes" / "1 note" / "No notes yet".
 * @param {number} count
 * @returns {string}
 */
export function notesLabel(count) {
  if (count === 0) {
    return 'No notes yet';
  }
  return count === 1 ? '1 note' : `${count} notes`;
}

/**
 * "2 photos" / "1 photo"; empty for none, so the card says nothing about photos.
 * @param {number} count
 * @returns {string}
 */
export function photosLabel(count) {
  if (count === 0) {
    return '';
  }
  return count === 1 ? '1 photo' : `${count} photos`;
}

/**
 * "12 m away"; under a metre reads as "here".
 * @param {number} meters
 * @returns {string}
 */
export function distanceLabel(meters) {
  const rounded = Math.round(meters);
  return rounded < 1 ? 'here' : `${rounded} m away`;
}
