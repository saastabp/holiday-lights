// The season-year rule (same rule and test cases as backend/holiday_lights/season.py).

/**
 * Return the season a moment belongs to: months from startMonth to December belong to that year's
 * season, earlier months to the previous year's, counted in the given time zone.
 * @param {Date} moment
 * @param {string} timeZone IANA name, e.g. "Pacific/Honolulu".
 * @param {number} startMonth 1-12.
 * @returns {number}
 */
export function seasonFor(moment, timeZone, startMonth) {
  const parts = new Intl.DateTimeFormat('en-US', { timeZone, year: 'numeric', month: 'numeric' }).formatToParts(
    moment,
  );
  const year = Number(parts.find((part) => part.type === 'year')?.value);
  const month = Number(parts.find((part) => part.type === 'month')?.value);
  return month >= startMonth ? year : year - 1;
}

/**
 * Seasons that can be viewed, newest first.
 * @param {number} first
 * @param {number} current
 * @returns {number[]}
 */
export function seasonRange(first, current) {
  const seasons = [];
  for (let season = current; season >= first; season -= 1) {
    seasons.push(season);
  }
  return seasons;
}

/**
 * A label such as "2026–27".
 * @param {number} season
 * @returns {string}
 */
export function seasonLabel(season) {
  return `${season}–${String((season + 1) % 100).padStart(2, '0')}`;
}
