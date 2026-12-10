// Short labels and messages shared by the card, the panel and the add sheet.

/** After adding a note in the panel: published, or held for the owner to check (PLAN 5.4, 7.5). */
export const NOTE_ADDED = 'Mahalo! Your note was added.';
export const NOTE_HELD = 'Mahalo! Your note will appear after a quick check.';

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
 * The hint under the add sheet's photos: how many are chosen against the limit, or that the last choice
 * had more than would fit (PLAN 5.3).
 * @param {number} count Photos in the list.
 * @param {number} max The most one submission takes.
 * @param {boolean} overLimit Whether the limit left some of the last choice out.
 * @returns {{text: string, isError: boolean}}
 */
export function picksHint(count, max, overLimit) {
  if (overLimit) {
    return { text: `Up to ${max} photos at a time, so the rest weren't added.`, isError: true };
  }
  const chosen = count === 0 ? `Up to ${max}.` : `${count} of ${max} chosen.`;
  return { text: `${chosen} They appear after a quick check.`, isError: false };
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

/**
 * What a busy submit button says, and the hint if the wait runs long (PLAN 5.3, 5.4). With a note, most of
 * the wait is its screening (PLAN 7.5).
 * @param {boolean} hasNote Whether the request carries a note.
 * @returns {{label: string, slowHint: string}}
 */
export function busyText(hasNote) {
  if (hasNote) {
    return { label: 'Checking…', slowHint: 'Still checking your note — this can take a few seconds.' };
  }
  return { label: 'Adding…', slowHint: 'Still adding — this can take a few seconds.' };
}

/**
 * The toast after "Add to map": what happened, and whether the note waits for a check (PLAN 5.3, 7.5).
 * @param {{created: boolean, noteAdded?: boolean, noteHeld?: boolean}} result
 * @returns {string}
 */
export function addedMessage(result) {
  if (result.created) {
    return result.noteHeld
      ? 'Added! Your tree is on the map. Your note will appear after a quick check.'
      : 'Added! Your tree is on the map. Mahalo!';
  }
  if (result.noteHeld) {
    return 'Already on the map — your note will appear after a quick check.';
  }
  return result.noteAdded ? 'Already on the map — your note was added.' : 'Already on the map.';
}
