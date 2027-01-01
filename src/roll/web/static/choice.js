// Which film a page is about: a new one, or one kept in the Fridge.
const GROUP_ICONS = {
  loaded: '<path d="M3 8h4l2-3h6l2 3h4v11H3z"/><circle cx="12" cy="13" r="3.5"/>',
  processing: '<path d="M9 3h6v3H9zM6 6h12v3H6zM7 9h10v12H7zM7 14h10"/>',
  available: '<path d="M6 3h5M5 5h7v15H5zM7 20v1h3v-1M12 8h8v9h-8M15 8v2M18 8v2M15 15v2M18 15v2"/>',
};

// fresh and fridge are the titles and hints of the two ways, in the order of first. groups are the
// statuses offered. changed() runs when the way, the film or its details are not what they were.
// The choice has from, 'new' or 'fridge', and film: a roll or a stock position, which has a quantity.
function filmChoice(host, { fresh, fridge, first, groups, empty, changed }) {
  const choice = { from: null, film: null, start, refresh };
  const ways = { new: fresh, fridge };
  const order = first === 'new' ? ['new', 'fridge'] : ['fridge', 'new'];
  host.innerHTML = `<fieldset class="source" aria-label="Film">${order
    .map((way) => `<label><input type="radio" name="from" value="${way}"><span>${ways[way][0]}<small>${ways[way][1]}</small></span></label>`)
    .join('')}</fieldset><div class="films" hidden></div>`;
  const list = host.querySelector('.films');
  let shown;

  const films = (status) => (status === 'available' ? shelf.stock.filter((item) => !item.failed) : rolls.filter((roll) => roll.status === status));
  const about = (film) =>
    (film.quantity ? [`${film.quantity} in the Fridge`, film.comment] : [film.custom_name, film.camera, 'loaded ' + film.loaded_at]).filter(Boolean).map(esc).join(' · ');

  function draw() {
    list.hidden = choice.from !== 'fridge';
    const offered = groups.map((status) => [status, films(status)]).filter(([, found]) => found.length);
    const { film } = choice;
    const html = film
      ? `<div class="taken"><p>${esc(film.film)}<small>${about(film)}</small></p><button type="button">Change film</button></div>`
      : offered
          .map(
            ([status, found]) => `<section><h3><svg viewBox="0 0 24 24" aria-hidden="true">${GROUP_ICONS[status]}</svg>${status === 'available' ? 'Available film' : statusTitle(status)}</h3>
        <ul>${found.map((item) => `<li><button type="button" data-film="${item.id}" data-status="${status}">${esc(item.film)}<small>${about(item)}</small></button></li>`).join('')}</ul></section>`,
          )
          .join('') || `<p class="empty">${empty}</p>`;
    if (html === shown) return; // an unchanged list keeps the focus
    list.innerHTML = shown = html;
    for (const button of list.querySelectorAll('[data-film]'))
      button.onclick = () => {
        choose(films(button.dataset.status).find((item) => String(item.id) === button.dataset.film));
        list.querySelector('.taken button').focus();
      };
    const again = list.querySelector('.taken button');
    if (again)
      again.onclick = () => {
        choose(null);
        list.querySelector('button')?.focus();
      };
  }
  function choose(film) {
    choice.film = film;
    draw();
    changed();
  }
  function start(from) {
    if (choice.from) return; // the user was faster
    choice.from = from;
    host.querySelector(`[value="${from}"]`).checked = true;
    draw();
    changed();
  }
  // The rolls and the stock were loaded again: a film that has gone is no longer chosen.
  function refresh() {
    const { film } = choice;
    if (film) choice.film = groups.flatMap(films).find((item) => item.id === film.id) || null;
    draw();
    changed();
  }
  for (const radio of host.querySelectorAll('input'))
    radio.onchange = () => {
      choice.from = radio.value;
      choice.film = null;
      draw();
      changed();
      if (radio.value === 'fridge') reload().then(refresh, (error) => notify(error.message));
    };
  return choice;
}
