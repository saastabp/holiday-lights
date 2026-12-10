// Which chosen photos the add sheet keeps (PLAN §5.3). The browser's file input forgets its last choice
// each time it opens, so the sheet keeps its own list: each choice adds to it, up to the most one
// submission takes, and a photo already listed isn't added twice.

/**
 * @typedef {object} PickedFile The parts of a chosen file that tell two choices of it apart.
 * @property {string} name
 * @property {number} size
 * @property {number} lastModified
 */

/**
 * Add newly chosen files to the list, in the order chosen. A file already listed is skipped, and so is
 * any file past the limit.
 * @template {PickedFile} T
 * @param {T[]} listed The files already listed.
 * @param {T[]} chosen The files just chosen.
 * @param {number} max The most one submission takes.
 * @returns {{picks: T[], overLimit: number}} The new list, and how many files the limit left out.
 */
export function addPicks(listed, chosen, max) {
  const picks = [...listed];
  let overLimit = 0;
  for (const file of chosen) {
    if (picks.some((pick) => isSameFile(pick, file))) {
      continue;
    }
    if (picks.length >= max) {
      overLimit += 1;
    } else {
      picks.push(file);
    }
  }
  return { picks, overLimit };
}

/**
 * Whether two choices are the same file.
 * @param {PickedFile} a
 * @param {PickedFile} b
 * @returns {boolean}
 */
function isSameFile(a, b) {
  return a.name === b.name && a.size === b.size && a.lastModified === b.lastModified;
}
