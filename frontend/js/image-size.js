// Size maths for shrinking photos before upload (PLAN §5.5); no DOM, so it runs in the node tests.

/**
 * The size that fits within a square of `maxEdge`, keeping the aspect ratio; never enlarges.
 * @param {number} width
 * @param {number} height
 * @param {number} maxEdge
 * @returns {{width: number, height: number}}
 */
export function fitWithin(width, height, maxEdge) {
  const scale = Math.min(1, maxEdge / Math.max(width, height));
  return {
    width: Math.max(1, Math.min(maxEdge, Math.round(width * scale))),
    height: Math.max(1, Math.min(maxEdge, Math.round(height * scale))),
  };
}
