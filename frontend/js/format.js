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
 * "12 m away"; under a metre reads as "here".
 * @param {number} meters
 * @returns {string}
 */
export function distanceLabel(meters) {
  const rounded = Math.round(meters);
  return rounded < 1 ? 'here' : `${rounded} m away`;
}
