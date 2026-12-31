// The text search of the archive; tests load it in Node.
// Any dash finds a hyphen: a lens stored as 35-70mm is shown as 35–70 mm.
const searchable = (text) => text.toLowerCase().replace(/[\u2010-\u2015\u2212]/g, '-');
function matchesQuery(roll, query) {
  const text = searchable( [roll.name, roll.comment, roll.camera, ...roll.lenses, roll.film, roll.loaded_at, ...roll.keywords, ...roll.features].join(' '));
  return searchable(query).split(/\s+/).every((word) => text.includes(word));
}
if (typeof module !== 'undefined') module.exports = { matchesQuery };
