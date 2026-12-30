// The text search of the archive; tests load it in Node.
function matchesQuery(roll, query) {
  const text = [roll.name, roll.comment, roll.camera, ...roll.lenses, roll.film, roll.loaded_at, ...roll.keywords, ...roll.features].join(' ').toLowerCase();
  return query.toLowerCase().split(/\s+/).every((word) => text.includes(word));
}
if (typeof module !== 'undefined') module.exports = { matchesQuery };
