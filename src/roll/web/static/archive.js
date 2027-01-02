const $ = (selector) => document.querySelector(selector);
const archive = $('#archive'),
  detail = $('#detail'),
  importer = $('#importer'),
  fridgeView = $('#fridge'),
  equipmentView = $('#equipment'),
  cameraView = $('#camera'),
  lensView = $('#lens'),
  newRoll = $('#new-roll');
const query = $('#query'),
  group = $('#group'),
  filters = $('#filters');
const confirmForm = $('#confirm');
let rolls = [],
  remote = false, // rl serve: contact sheets are made in the browser, scans stay local
  analytics = null, // rl serve: ask, on or off; null when there is nothing to ask
  matches = 0, // rolls the archive shows now
  shelfReady = false, // a camera or lens page says "not found" only once equipment has arrived
  scanSet, // what the import page will import
  importFilm, // which film it is for, and the same of Load into camera: see choice.js
  loadFilm,
  requestId, // of the roll these pages create: a repeat of a lost request makes no second one
  notice = '', // shown on the next page
  root,
  warnings = [],
  shelf = {
    stock: [],
    films: [],
    cameras: [],
    formats: [],
    equipment: { cameras: [], lenses: [], adapters: [], mounts: [] },
  };
const fields = { loaded_at: 'Date', film: 'Film stock', camera: 'Camera', lenses: 'Lens', keywords: 'Tags' };
const esc = (value) =>
  String(value)
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;');
const notify = (message) => {
  $('#notice').textContent = message;
};

async function run(button, action) {
  notify('');
  button.disabled = true;
  const label = button.textContent;
  button.textContent = 'Working…';
  try {
    await action();
  } catch (error) {
    if (error.name === 'AbortError') return; // a newer selection took over
    const errorBox = button.closest('dialog[open]')?.querySelector('.error');
    if (errorBox) {
      errorBox.textContent = error.message;
      errorBox.scrollIntoView({ block: 'nearest' });
    } else {
      notify(error.message);
      window.scrollTo(0, 0);
    }
  } finally {
    button.disabled = false;
    button.textContent = label;
  }
}

function values(roll, key) {
  if (key === 'keywords' || key === 'lenses') return roll[key];
  if (key === 'loaded_at') return [roll.loaded_at.slice(0, 4)];
  return [roll[key]];
}

// The archive shows archived rolls, with a contact sheet or not; the fridge lists the rest.
const isArchived = (roll) => roll.status === 'archived';
const archived = () => rolls.filter(isArchived);

function setupFilters() {
  const previous = Object.fromEntries([...filters.children].map((s) => [s.name, s.value]));
  filters.replaceChildren();
  for (const [key, label] of Object.entries(fields)) {
    const select = document.createElement('select');
    select.name = key;
    select.setAttribute('aria-label', label);
    select.add(new Option(label, ''));
    const choices = [...new Set(archived().flatMap((r) => values(r, key)))].sort();
    if (key === 'loaded_at') choices.reverse();
    for (const value of choices)
      select.add(new Option(key === 'lenses' ? lensText(value) : value, value, false, value === previous[key]));
    filters.append(select);
  }
}

function sheet(roll) {
  if (roll.sheet)
    return `<img loading="lazy" src="/api/sheet/${roll.id}?${changed[roll.id] || ''}" alt="Contact sheet — ${esc(roll.name)}">`;
  const reason = remote
    ? 'No contact sheet yet.'
    : !roll.scans
      ? 'No scans yet.'
    : roll.status === 'failed'
      ? 'Contact sheets are not built for failed rolls.'
      : 'No contact sheet yet. Build it from the roll page.';
  return `<div class="missing">${reason}</div>`;
}

const today = () => new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 10);

const changed = {}; // a new address per change: the browser shows the old sheet for a known one
function keep(roll) {
  changed[roll.id] = Date.now();
  const index = rolls.findIndex((r) => r.id === roll.id);
  if (index < 0) rolls.unshift(roll); // the newest of its day comes first, as on the server
  else rolls[index] = roll;
  rolls.sort((a, b) => b.loaded_at.localeCompare(a.loaded_at));
  setupFilters();
  return roll;
}

async function reload() {
  ({ rolls } = await api('rolls'));
  setupFilters();
  await loadShelf();
}

// An earlier request saved the roll, but its answer was lost and the form changed since.
async function openSaved(error) {
  await reload();
  notice = error.message;
  location.replace('#' + error.saved);
}
// Saves a page with a film choice. When the roll or the stock changed meanwhile, the page shows
// the film as it is now and keeps everything else.
async function savingFilm(choice, operation, action) {
  try {
    return await saving(operation, action);
  } catch (error) {
    if (error.saved) await openSaved(error);
    else if (error.status === 409) {
      const { film } = choice;
      await reload();
      choice.refresh?.(); // rl web has no choice at import
      const now = film && rolls.find((r) => r.id === film.id);
      if (now && now.status !== film.status) error.message = `This roll changed meanwhile: it is ${statusTitle(now.status)} now.`;
      error.message += ' Nothing was saved this time; what you entered is still here.';
    }
    throw error;
  }
}

async function loadShelf(data) {
  shelf = data || (await api('stock'));
  shelfReady = true;
  $('#films').replaceChildren(...shelf.films.map((film) => new Option(film.label)));
  $('#cameras').replaceChildren(...shelf.cameras.map((value) => new Option(value)));
  $('#mounts').replaceChildren(...shelf.equipment.mounts.map((value) => new Option(value)));
  for (const field of document.querySelectorAll('.gear-add .mount')) keepMountChoice(field);
  for (const form of document.forms) {
    if (form.elements.film_format) syncFilm(form);
    if (form.querySelector('.lenses')) syncLenses(form);
  }
  renderShelf();
  renderRolls();
  renderEquipment();
  if (!cameraView.hidden) renderCamera();
  if (!lensView.hidden) renderLens();
}

// A film typed in a form is a saved one, chosen by its label, or a new one that needs ISO and format.
const fold = (value) => value.trim().replace(/\s+/g, ' ').toLowerCase();
// A typed hyphen finds the dash of an ISO range, as in films.fold.
const foldFilm = (label) => fold(label).replace(/( · iso \d+) ?[-–] ?(?=\d+( · |$))/, '$1–');
const savedFilm = (value) => shelf.films.find((film) => foldFilm(film.label) === foldFilm(value));
// An ISO as films.parse_iso reads it and labels show it: 200 or 100–400. Empty when it is not valid.
function isoText(value) {
  const found = /^\s*(\d{1,9})\s*(?:[-–]\s*(\d{1,9})\s*)?$/.exec(value);
  const low = Number(found?.[1]),
    high = Number(found?.[2] ?? low);
  if (!found || !low || low > high) return '';
  return low === high ? String(low) : `${low}–${high}`;
}
const typedLabel = (film, iso, format) => [film.value.trim(), isoText(iso.value) && 'ISO ' + isoText(iso.value), format.value].filter(Boolean).join(' · ');
const exposureField = (value) =>
  `<label>Exposure index (EI)<input name="exposure_index" type="number" min="1" max="999999999" step="1" inputmode="numeric" placeholder="e.g. 200 (optional)" value="${value ?? ''}"></label>`;
function syncFilm(form) {
  const value = form.elements.film.value,
    fresh = !!value.trim() && !savedFilm(value),
    format = form.elements.film_format;
  if (format.options.length !== shelf.formats.length + 1)
    format.replaceChildren(new Option('Choose', ''), ...shelf.formats.map((f) => new Option(f)));
  for (const label of form.querySelectorAll('.film-new')) label.hidden = !fresh;
  // Disabled fields are neither checked nor sent: a saved film keeps its own ISO and format.
  form.elements.film_iso.disabled = format.disabled = !fresh;
}
document.addEventListener('input', (e) => {
  if (e.target.name === 'film' && e.target.form?.elements.film_format) syncFilm(e.target.form);
  if (e.target.name === 'film_iso')
    e.target.setCustomValidity(!e.target.value.trim() || isoText(e.target.value) ? '' : 'Enter a whole number above zero or a range from low to high, such as 200 or 100–400.');
});
// The label a film will have, for contact sheet titles drawn before it is saved.
function filmLabel(form) {
  const { film, film_iso: iso, film_format: format } = form.elements;
  return iso.disabled ? savedFilm(film.value)?.label || film.value.trim() : typedLabel(film, iso, format);
}

function nextStep(roll) {
  if (isArchived(roll)) return 'In the archive';
  if (roll.status === 'loaded') return 'In camera' + (roll.sheet ? ' · Has a contact sheet' : '');
  if (roll.status === 'failed')
    return ['Failed', roll.failed_from && 'was ' + statusTitle(roll.failed_from), esc(roll.failed_comment)].filter(Boolean).join(' · ');
  if (roll.sheet) return 'Has a contact sheet. Check it and move the roll to the archive';
  if (remote) return 'Add a contact sheet';
  return roll.scans ? 'Build the contact sheet' : 'Add scans';
}

const pieces = (items) => items.reduce((sum, item) => sum + item.quantity, 0);
const padded = (n) => (n ? String(n).padStart(2, '0') : '');
// The title of a roll without a name is this date already.
const loadedOn = (roll) => (roll.custom_name ? `<time>${esc(roll.loaded_at)}</time>` : '');
const rollCard = (roll, step) => `<li${isArchived(roll) ? '' : ' class="pending"'}><a class="card" href="#${roll.id}">
      <div class="card-head"><h2 title="${esc(roll.name)}">${esc(roll.name)}</h2>${loadedOn(roll)}</div>
      <p class="technical">${[roll.camera, roll.lenses.map(lensText).join(', '), roll.film].filter(Boolean).map(esc).join('<b>/</b>')}</p>
      ${step ? `<p class="step">${step}</p>` : ''}</a></li>`;

// The rolls by status, all but the archived ones. Then the films shot, from the rolls.
function fridgeRoll(roll) {
  const li = document.createElement('li');
  const camera = [roll.camera, ...roll.lenses.map(lensText)].filter(Boolean).map(esc).join(' · ');
  const failed = roll.status === 'failed';
  const processing = roll.status === 'processing';
  const step = failed
    ? [roll.failed_from ? 'Was ' + statusTitle(roll.failed_from) : 'Previous stage unknown', esc(roll.failed_comment)].filter(Boolean).join(' · ')
    : roll.sheet ? (processing ? 'Review contact sheet' : 'Contact sheet available')
    : processing ? (remote || !roll.scans ? nextStep(roll) : 'Ready to build a contact sheet') : '';
  const action = processing && !roll.sheet && (remote || !roll.scans) ? '/attach' : '';
  li.innerHTML = `<div class="card">
    <div class="card-head"><h2><a class="card-link" href="#${roll.id}${action}">${esc(roll.name)}</a></h2></div>
    <p class="technical">${[loadedOn(roll), camera].filter(Boolean).join(' · ')}</p>
    <p class="technical">${esc(roll.film)}</p>
    <div class="card-actions">
      ${step ? `<p class="step">${step}</p>` : ''}
      <button data-act="edit" aria-label="Edit ${esc(roll.name)}">Edit</button>
    </div></div>`;
  li.querySelector('[data-act="edit"]').onclick = () => editCard(roll);
  return li;
}

function renderRolls() {
  const loaded = rolls.filter((r) => r.status === 'loaded');
  $('#loaded-count').textContent = padded(loaded.length);
  $('#loaded').replaceChildren(...loaded.map(fridgeRoll));
  if (!loaded.length) $('#loaded').innerHTML = '<li class="empty">No film in a camera. Choose Load into camera on a film above.</li>';
  const spoiled = shelf.stock.filter((item) => item.failed);
  for (const [status, extra] of [['processing', 0], ['failed', pieces(spoiled)]]) {
    const own = rolls.filter((r) => r.status === status);
    $(`#${status}-section`).hidden = !own.length && !extra;
    $(`#${status}-count`).textContent = padded(own.length + extra);
    $('#' + status).replaceChildren(...own.map(fridgeRoll));
  }
  $('#failed-stock').replaceChildren(...spoiled.map(stockCard));
  renderFilmStats();
}

// Rolls and stock name their film by label, and labels are unique per film (films.key).
const filmOf = (label) => shelf.films.find((film) => film.label === label) || { id: label, name: label, label };
const filmFacts = (film) =>
  `<p class="technical">${film.iso ? 'ISO ' + film.iso : 'ISO not set'} · ${film.format ? esc(film.format) : 'Format not set'}</p>`;

// Rolls that are not in a camera, grouped by film.
function filmStats() {
  const groups = new Map();
  for (const roll of rolls) {
    if (roll.status === 'loaded') continue;
    const film = filmOf(roll.film);
    const group = groups.get(film.id) || { film, rolls: [] };
    group.rolls.push(roll);
    groups.set(film.id, group);
  }
  return [...groups.values()]
    .map(({ film, rolls: own }) => ({
      film,
      shot: own.length,
      last: own.reduce((max, r) => (r.loaded_at > max ? r.loaded_at : max), '').slice(0, 10),
      archived: archived().filter((r) => r.film === film.label).length,
    }))
    .sort((a, b) => b.shot - a.shot || naturalOrder.compare(a.film.name, b.film.name) || naturalOrder.compare(a.film.label, b.film.label));
}

function renderFilmStats() {
  if (!shelf.formats.length) return; // the films are not loaded yet: wait instead of showing labels only
  const list = $('#film-stats'),
    stats = filmStats();
  $('#film-stats-count').textContent = padded(stats.length);
  list.innerHTML = stats.length
    ? stats
        .map(({ film, shot, last, archived }) => `<li><div class="card"><div class="card-head"><h2>${
          archived ? `<a class="card-link" href="#" data-film="${esc(film.label)}">${esc(film.name)}</a>` : esc(film.name)
        }</h2></div>
      ${filmFacts(film)}
      <p class="step"><span class="count">${shot}</span> ${shot === 1 ? 'roll' : 'rolls'} used · ${archived} archived</p>
      <p class="step">Last loaded <time>${esc(last)}</time></p></div></li>`)
        .join('')
    : '<li class="empty">No films shot yet. A film counts here once its roll leaves the camera.</li>';
  filterLinks(list, 'film');
}

// Links that open the archive filtered by one value; the click runs before the hash changes.
function filterLinks(list, key) {
  for (const link of list.querySelectorAll(`[data-${key}]`))
    link.onclick = () => {
      track('archive_searched', { tool: 'filter', field: key, found: true }); // the link counts its rolls
      query.value = '';
      for (const select of filters.children) select.value = select.name === key ? link.dataset[key] : '';
    };
}

// A 409 means the fridge changed meanwhile: show it as it is now and let the user choose again.
function shelfAction(button, action) {
  return run(button, async () => {
    try {
      await action();
    } catch (error) {
      await shelfChanged(error);
      throw error;
    }
  });
}
async function shelfChanged(error) {
  if (error.saved) return openSaved(error);
  if (error.status !== 409) return;
  await reload();
  error.message += ' The fridge is up to date now.';
}

const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;

const checkedLenses = (form) => [...form.querySelectorAll('.lenses input:checked')].map((input) => input.value);

// The lens field of a roll form follows its camera: hidden for a fixed lens, a one-time question
// when a saved camera has no lens type, a list otherwise. A camera typed anew is asked about
// once saved, so a typo never becomes a camera. A roll that has lenses always shows them.
// Lenses that fit come first; any lens can be chosen.
function syncLenses(form, chosen = checkedLenses(form)) {
  const box = form.querySelector('.lenses');
  const { cameras, lenses } = shelf.equipment;
  const name = form.elements.camera.value;
  const camera = cameras.find((c) => fold(c.name) === fold(name));
  const type = camera ? camera.interchangeable : null;
  box.hidden = !chosen.length && (!name.trim() || type === false);
  if (box.hidden) return box.replaceChildren();
  if (camera && type === null && !chosen.length) {
    box.innerHTML = `<p class="technical">Lens: <button type="button" data-type="0">Fixed</button> · <button type="button" data-type="1">Interchangeable</button></p>`;
    for (const button of box.querySelectorAll('button'))
      // Only this field changes, so a form open in the Fridge stays open.
      button.onclick = () =>
        run(button, async () => {
          const type = { name, interchangeable: button.dataset.type === '1', mount: camera.mount || '' };
          shelf.equipment = (await api('cameras', type)).equipment;
          syncLenses(form);
        });
    return;
  }
  const via = (lens) => lens.fits.find((f) => fold(f.camera) === fold(name));
  const rank = (lens) => (!via(lens) ? 2 : via(lens).via ? 1 : 0);
  // Chosen lenses show even before the equipment list arrives, so a save never drops them.
  const missing = chosen.filter((label) => !lenses.some((lens) => lens.label === label));
  const sorted = [...lenses, ...missing.map((label) => ({ label, fits: [] }))].sort((a, b) => rank(a) - rank(b));
  box.innerHTML =
    '<p class="technical">Lenses</p>' +
    (sorted.length
      ? sorted
          .map(
            (lens) =>
              `<label class="check"><input type="checkbox" value="${esc(lens.label)}"${chosen.includes(lens.label) ? ' checked' : ''}>${esc(lensText(lens.label))}${via(lens)?.via ? `<small>through ${esc(via(lens).via)}</small>` : ''}</label>`,
          )
          .join('')
      : '<p class="step">No lenses yet. Add them in <a href="#equipment">Equipment</a>.</p>');
}

// Only the chosen card of a list shows a form.
function openCardForm(list, li, form) {
  const show = form.hidden;
  const top = li.getBoundingClientRect().top;
  for (const other of list.children) {
    other.classList.remove('open');
    other.querySelectorAll(':scope > form').forEach((f) => (f.hidden = true));
  }
  form.hidden = !show;
  li.classList.toggle('open', show);
  for (const menu of li.querySelectorAll('details')) menu.open = false;
  scrollBy(0, li.getBoundingClientRect().top - top); // a form closed above must not move the chosen card
  if (show) form.elements[0].focus();
}

const counter = (selector, n) => ($(selector).textContent = n ? String(n).padStart(2, '0') : '');
// A camera's mount matters only with an interchangeable lens.
const syncMount = (form) => (form.querySelector('.mount').hidden = !form.elements.interchangeable.checked);
// Who does not know mount names picks the cameras: a mount shows the cameras that have it, and a
// camera without one lends its name to a new mount (equipment.camera_mount).
function mountField(label, current = '', self = '') {
  const { cameras, mounts } = shelf.equipment;
  const others = cameras.filter((c) => c.name !== self);
  const option = (value, text, selected = false) =>
    `<option value="${esc(value)}"${selected ? ' selected' : ''}>${esc(text)}</option>`;
  return `<label>${label}<select name="mount_choice">${[
    option('', 'Not set'),
    ...mounts.map((m) => {
      const names = others.filter((c) => c.mount === m).map((c) => c.name);
      return option('mount:' + m, names.length ? `${m} — ${names.join(', ')}` : m, m === current);
    }),
    ...others.filter((c) => !c.mount && c.interchangeable !== false).map((c) => option('camera:' + c.name, c.name)),
    option('other', 'Other mount…'),
  ].join('')}</select></label>
    <label class="mount-other" hidden>Mount<input name="mount" list="mounts" maxlength="512" placeholder="Nikon F"></label>`;
}
// An open add form keeps its choice when the lists change; a camera that got a mount meanwhile
// is chosen by that mount.
function keepMountChoice(field) {
  const choice = field.querySelector('select')?.value || '';
  const typed = field.querySelector('input')?.value || '';
  field.innerHTML = mountField(field.dataset.label);
  const camera = choice.startsWith('camera:') && shelf.equipment.cameras.find((c) => 'camera:' + c.name === choice);
  const select = field.querySelector('select');
  select.value = camera?.mount ? 'mount:' + camera.mount : choice;
  if (select.selectedIndex < 0) select.selectedIndex = 0;
  field.querySelector('input').value = typed;
  field.querySelector('.mount-other').hidden = select.value !== 'other';
}
// What the server takes instead of mount_choice, which it refuses; undefined is not sent.
function mountData(form) {
  const choice = form.elements.mount_choice.value;
  const data = { mount_choice: undefined, mount: '', with_camera: '' };
  if (choice === 'other') data.mount = form.elements.mount.value;
  else if (choice.startsWith('camera:')) data.with_camera = choice.slice('camera:'.length);
  else data.mount = choice.slice('mount:'.length);
  return data;
}
document.addEventListener('change', (e) => {
  if (e.target.name === 'mount_choice') e.target.form.querySelector('.mount-other').hidden = e.target.value !== 'other';
});
// Rolls keep their equipment, so only what no roll uses can go.
const saveRow = (what, used, link) =>
  `<div class="actions"><button class="primary">Save</button>${used ? '' : `<button type="button" data-act="delete">Delete ${what}</button>`}</div>` +
  (used
    ? `<p class="step">Used by ${link ? `<a href="${esc(link)}">${plural(used, 'roll')}</a>` : plural(used, 'roll')}, so it cannot be deleted.</p>`
    : '');
function onDelete(li, kind, name, effect = '') {
  const button = li.querySelector('[data-act="delete"]');
  if (!button) return;
  button.onclick = () => {
    if (!confirm(`Delete ${kind === 'lenses' ? lensText(name) : name}? ${effect}This cannot be undone.`)) return;
    run(button, async () => {
      await loadShelf(await api('equipment/delete', { kind, name }));
      if (equipmentView.hidden) location.replace('#equipment'); // its own page is gone
    });
  };
}
const menu = (label, action, step, act = 'edit') =>
  `<div class="card-actions">${step ? `<p class="step">${step}</p>` : ''}<details class="menu"><summary aria-label="More for ${esc(label)}">•••</summary>
    <div><button data-act="${act}">${action}</button></div></details></div>`;

function renderEquipment() {
  const { cameras, lenses, adapters } = shelf.equipment;
  counter('#cameras-count', cameras.length);
  counter('#lenses-count', lenses.length);
  counter('#adapters-count', adapters.length);
  renderCameras(cameras);
  renderLenses(lenses);
  const list = $('#adapter-list');
  list.innerHTML = adapters.length
    ? adapters
        .map(
          (a) => `<li><div class="card"><div class="card-head"><h2 title="${esc(a.name)}">${esc(a.name)}</h2></div>
      <p class="technical">Lens side ${esc(a.lens_mount)} · camera side ${esc(a.camera_mount)}</p>
      ${menu(a.name, 'Delete adapter', '', 'delete')}</div></li>`,
        )
        .join('')
    : '<li class="empty">No adapters yet. Add one when a lens needs it to fit a camera.</li>';
  adapters.forEach((a, i) => onDelete(list.children[i], 'adapters', a.name, 'Lenses will no longer fit cameras through it. '));
}

// Details are stored in a form that is easy to type, 35-70mm and f/3.5-4.5, and shown as 35–70 mm
// and f/3.5–4.5. Only for display: saves and filters use the stored label.
const spec = (part) => part.replace(/^(f\/)?([\d.]+)-([\d.]+)(?=mm$|$)/, '$1$2–$3').replace(/^([\d.–]+)mm$/, '$1 mm');
const lensText = (label) => label.split(' · ').map((part, i) => (i ? spec(part) : part)).join(' · ');
// A lens card is titled with the name alone; the details go below it.
const lensFacts = (lens, fit) =>
  [spec(lens.focal || ''), spec(lens.aperture || ''), fit, lens.macro && 'Macro'].filter(Boolean).map(esc).join(' · ');
const cameraLink = (name) => '#camera/' + encodeURIComponent(name);
const lensTitle = (lens) =>
  `<h2 title="${esc(lens.name)}"><a href="#lens/${lens.id}">${esc(lens.name)}</a></h2>`; // by id: a link outlives a rename

// Counts cover every roll; the archive link shows only archived ones, as the archive does.
function renderCameras(cameras) {
  const list = $('#camera-list');
  list.replaceChildren();
  if (!cameras.length) list.innerHTML = '<li class="empty">No cameras yet. Choose ＋ Add camera to add one.</li>';
  for (const camera of cameras) list.append(cameraCard(camera, list));
  filterLinks(list, 'camera');
}

// A camera card in Equipment, or the head of its own page without the name and the last roll.
function cameraCard(camera, list, page = false) {
  const { name, interchangeable, mount } = camera;
  const own = rolls.filter((r) => r.camera === name);
  const last = own[0];
  const archivedCount = own.filter(isArchived).length;
  const step = archivedCount
    ? `<a href="#" data-camera="${esc(name)}">${plural(archivedCount, 'roll')} in the archive</a>`
    : page
      ? ''
      : own.length
        ? 'Not in the archive yet. Find its rolls in the <a href="#fridge">Fridge</a>.'
        : 'Load a film into it from the <a href="#fridge">Fridge</a>.';
  const lens =
    interchangeable === null
      ? 'Lens type not set: <button data-type="0">Fixed</button> · <button data-type="1">Interchangeable</button>'
      : interchangeable
        ? ['Interchangeable lens', mount || 'mount not set'].map(esc).join(' · ')
        : 'Fixed lens';
  const li = document.createElement('li');
  li.innerHTML = `<div class="card">${page ? '' : `<div class="card-head"><h2 title="${esc(name)}"><a href="${esc(cameraLink(name))}">${esc(name)}</a></h2>
        <span class="count${own.length ? '' : ' none'}" aria-label="${plural(own.length, 'roll')}">${own.length}</span></div>`}
      <p class="technical">${lens}</p>
      ${page ? '' : `<p class="technical">${last ? `Last: <a href="#${last.id}">${esc(last.name)}</a>${last.name.includes(last.loaded_at) ? '' : ' · ' + esc(last.loaded_at)}` : 'No rolls yet'}</p>`}
      ${menu(name, 'Edit camera', step)}</div>
      <form hidden>
        <label class="check"><input name="interchangeable" type="checkbox"${interchangeable ? ' checked' : ''}>Interchangeable lens</label>
        <div class="mount">${mountField('Takes lenses of', mount || '', name)}</div>
        ${saveRow('camera', own.length, page ? '' : cameraLink(name))}</form>`;
  onDelete(li, 'cameras', name);
  const form = li.querySelector('form');
  const save = (button, kind) =>
    run(button, async () =>
      loadShelf(await api('cameras', { name, interchangeable: kind, ...(kind ? mountData(form) : {}) })),
    );
  for (const button of li.querySelectorAll('[data-type]')) button.onclick = () => save(button, button.dataset.type === '1');
  li.querySelector('[data-act="edit"]').onclick = () => openCardForm(list, li, form);
  form.elements.interchangeable.onchange = () => syncMount(form);
  syncMount(form);
  form.onsubmit = (e) => {
    e.preventDefault();
    save(form.querySelector('.primary'), form.elements.interchangeable.checked);
  };
  return li;
}

// #camera/<name>: the camera, the lenses that fit it, directly first, and all its rolls.
function renderCamera() {
  let name = '';
  try {
    name = decodeURIComponent(location.hash.slice('#camera/'.length));
  } catch {} // a broken link is a camera that is not found
  const camera = shelf.equipment.cameras.find((c) => c.name === name);
  $('#camera-name').textContent = camera ? name : shelfReady ? 'Camera not found' : '';
  for (const part of cameraView.querySelectorAll('.cards, h3')) part.hidden = !camera;
  if (!camera) return;
  const about = $('#camera-about');
  about.replaceChildren(cameraCard(camera, about, true));
  filterLinks(about, 'camera');

  const fit = shelf.equipment.lenses
    .flatMap((lens) => lens.fits.filter((f) => f.camera === name).map((f) => ({ lens, via: f.via })))
    .sort((a, b) => !!a.via - !!b.via);
  const lenses = $('#camera-lenses');
  lenses.hidden = $('#camera-lenses-head').hidden = !camera.interchangeable;
  counter('#camera-lenses-count', fit.length);
  lenses.innerHTML = fit.length
    ? fit
        .map(
          ({ lens, via }) => `<li><div class="card"><div class="card-head">${lensTitle(lens)}</div>
      <p class="technical">${lensFacts(lens, via ? 'Through ' + via : lens.mount)}</p></div></li>`,
        )
        .join('')
    : `<li class="empty">${camera.mount ? 'No lens with this mount or an adapter for it yet.' : 'No lens fits it yet. Choose this camera under Fits when you add or edit a lens in <a href="#equipment">Equipment</a>.'}</li>`;

  const own = rolls.filter((r) => r.camera === name);
  counter('#camera-rolls-count', own.length);
  $('#camera-rolls').innerHTML = own.length
    ? own.map((roll) => rollCard(roll, nextStep(roll))).join('')
    : '<li class="empty">No rolls yet. Load a film into it from the <a href="#fridge">Fridge</a>.</li>';
}

const shotWith = (lens) => rolls.filter((r) => r.lenses.includes(lens.label));
function lensMenu(lens) {
  const count = shotWith(lens).filter(isArchived).length;
  const link = `<a href="#" data-lenses="${esc(lens.label)}">${plural(count, 'roll')} in the archive</a>`;
  return menu(lensText(lens.label), 'Edit lens', count ? link : '');
}

// #lens/<id>: the lens, the cameras it fits, directly first, and all its rolls. /edit opens its form.
function renderLens() {
  const [, id, edit] = location.hash.split('/');
  const about = $('#lens-about');
  if (about.querySelector('form:not([hidden])')) return; // a list that arrives late must not wipe what is typed
  const lens = shelf.equipment.lenses.find((l) => String(l.id) === id);
  $('#lens-name').textContent = lens ? lens.name : shelfReady ? 'Lens not found' : '';
  for (const part of lensView.querySelectorAll('.cards, h3')) part.hidden = !lens;
  if (!lens) return;
  const own = shotWith(lens);
  const li = document.createElement('li');
  li.innerHTML = `<div class="card"><p class="technical">${lensFacts(lens, lens.mount || 'Mount not set')}</p>
      ${lens.comment ? `<p>${esc(lens.comment)}</p>` : ''}
      ${lensMenu(lens)}</div>
      <form hidden>
        <label>Lens<input name="name" required maxlength="512" value="${esc(lens.name)}"></label>
        <label>Focal length<input name="focal" maxlength="64" value="${esc(lens.focal || '')}"></label>
        <label>Max. aperture<input name="aperture" maxlength="64" value="${esc(lens.aperture || '')}"></label>
        <label class="check"><input name="macro" type="checkbox"${lens.macro ? ' checked' : ''}>Macro capability</label>
        <div class="mount">${mountField('Fits', lens.mount || '')}</div>
        <label>Note<input name="comment" maxlength="512" value="${esc(lens.comment || '')}"></label>
        ${saveRow('lens', own.length)}</form>`;
  about.replaceChildren(li);
  filterLinks(about, 'lenses');
  onDelete(li, 'lenses', lens.label);
  const form = li.querySelector('form');
  li.querySelector('[data-act="edit"]').onclick = () => openCardForm(about, li, form);
  form.onsubmit = (e) => {
    e.preventDefault();
    run(form.querySelector('.primary'), async () => {
      const result = await api('lenses/' + lens.id, { ...Object.fromEntries(new FormData(form)), ...mountData(form) });
      // Rolls and open roll forms name a lens by its label, which may have changed.
      const { label } = result.equipment.lenses.find((l) => l.id === lens.id);
      for (const roll of rolls) roll.lenses = roll.lenses.map((l) => (l === lens.label ? label : l));
      for (const box of document.querySelectorAll('.lenses input')) if (box.value === lens.label) box.value = label;
      setupFilters();
      form.hidden = true;
      if (edit) history.replaceState(null, '', '#lens/' + id);
      await loadShelf(result);
    });
  };

  counter('#lens-cameras-count', lens.fits.length);
  $('#lens-cameras').innerHTML = lens.fits.length
    ? [...lens.fits]
        .sort((a, b) => !!a.via - !!b.via)
        .map(
          ({ camera, via }) => `<li><div class="card"><div class="card-head"><h2 title="${esc(camera)}"><a href="${esc(cameraLink(camera))}">${esc(camera)}</a></h2></div>
      <p class="technical">${esc(via ? 'Through ' + via : lens.mount)}</p></div></li>`,
        )
        .join('')
    : `<li class="empty">${lens.mount ? 'No camera with this mount or an adapter for it yet.' : 'Choose Edit lens to say which cameras it fits.'}</li>`;

  counter('#lens-rolls-count', own.length);
  $('#lens-rolls').innerHTML = own.length
    ? own.map((roll) => rollCard(roll, nextStep(roll))).join('')
    : '<li class="empty">No rolls with this lens yet.</li>';
  if (edit) openCardForm(about, li, form);
}

function renderLenses(lenses) {
  const list = $('#lens-list');
  list.replaceChildren();
  if (!lenses.length) list.innerHTML = '<li class="empty">No lenses yet. Choose ＋ Add lens to add one.</li>';
  for (const lens of lenses) {
    const own = shotWith(lens).length;
    const direct = lens.fits.filter((f) => !f.via).map((f) => esc(f.camera));
    const adapted = lens.fits.filter((f) => f.via).map((f) => `${esc(f.camera)} through ${esc(f.via)}`);
    const fits = [...direct, ...adapted].length ? 'Fits ' + [...direct, ...adapted].join(', ') : '';
    const li = document.createElement('li');
    li.innerHTML = `<div class="card"><div class="card-head">${lensTitle(lens)}
        <span class="count${own ? '' : ' none'}" aria-label="${plural(own, 'roll')}">${own}</span></div>
      <p class="technical">${lensFacts(lens, lens.mount || 'Mount not set')}</p>
      <p class="step">${fits || (lens.mount ? 'No camera with this mount or an adapter for it yet.' : 'Choose Edit lens to say which cameras it fits.')}</p>
      ${lensMenu(lens)}</div>`;
    li.querySelector('[data-act="edit"]').onclick = () => (location.hash = `lens/${lens.id}/edit`);
    list.append(li);
  }
  filterLinks(list, 'lenses');
}

function deletionEffect(roll) {
  if (!remote) return 'Local scans and contact sheets stay in their folder.';
  return roll.sheet ? 'The uploaded contact sheet will also be deleted.' : '';
}

function editCard(item) {
  const editor = $('#film-editor');
  const stock = !!item.quantity;
  const film = filmOf(item.film);
  const positions = shelf.stock.filter((s) => s.film === item.film).length;
  const records = rolls.filter((r) => r.film === item.film);
  const scope = `${plural(positions, 'stock position')} and ${plural(records.length, 'roll')} (${records.filter(isArchived).length} archived)`;
  const shared = positions + records.length > 1;
  const title = stock ? 'Edit film' : 'Edit roll';
  editor.innerHTML = `<h2 id="editor-title">${title}</h2>
    <p class="step" ${stock ? 'hidden' : ''}>${stock ? esc(item.film) + ' · ×' + item.quantity : esc(item.name) + ' · ' + esc(item.camera)}</p>
    <p class="error" role="alert"></p>
    <form class="fields">
      ${stock ? '' : `<label>Roll name<input name="name" maxlength="512" value="${esc(item.custom_name)}" placeholder="${esc(item.loaded_at)}"></label>`}
      <label>Film name<input name="film" required maxlength="512" value="${esc(film.name)}"></label>
      <div class="film-details">
        <label>ISO<input name="film_iso" maxlength="32" value="${film.iso || ''}"><small>Single value or range, e.g. 200 or 100–400.</small></label>
        <label>Format<select name="format"><option value="">Choose</option>
          ${shelf.formats.map((f) => `<option${film.format === f ? ' selected' : ''}>${esc(f)}</option>`).join('')}</select></label>
      </div>
      ${shared ? `<label class="scope" hidden>Apply film changes to<select name="scope"><option value="one">Only this ${stock ? 'position' : 'roll'}</option>
        <option value="all">All uses of this film</option></select></label>` : ''}
      ${stock ? `<label>Quantity<input name="quantity" type="number" min="1" required value="${item.quantity}"></label>` : ''}
      ${stock ? '' : exposureField(item.exposure_index)}
      <label>Note<input name="comment" maxlength="512" value="${esc(item.comment || '')}"></label>
      <div class="actions"><button class="primary">Save</button><button type="button" data-act="cancel">Cancel</button></div>
      <div class="actions secondary">
        ${stock && !item.failed ? '<button type="button" data-act="fail">Mark as failed</button>' : ''}
        <button type="button" data-act="delete">Delete</button>
      </div>
    </form>
    <form class="fields confirm" hidden></form>`;
  const [form, confirmation] = editor.querySelectorAll('form');
  const fields = form.elements;
  const filmChanged = () =>
    fields.film.value.trim() !== film.name ||
    (isoText(fields.film_iso.value) || fields.film_iso.value.trim()) !== (film.iso || '') ||
    fields.format.value !== (film.format || '');
  form.oninput = () => {
    if (shared) form.querySelector('.scope').hidden = !filmChanged();
  };
  form.querySelector('[data-act="cancel"]').onclick = () => editor.close();
  form.onsubmit = (event) => {
    event.preventDefault();
    const data = {
      previous: item.film,
      ...(stock ? { stock_id: item.id, expected: item.quantity } : { roll_id: item.id }),
    };
    if (stock && Number(fields.quantity.value) !== item.quantity) data.quantity = Number(fields.quantity.value);
    if (!stock && fields.name.value.trim() !== item.custom_name) data.name = fields.name.value.trim();
    if (!stock && fields.exposure_index.value !== String(item.exposure_index ?? '')) data.exposure_index = fields.exposure_index.value;
    if (fields.comment.value.trim() !== (item.comment || '')) data.comment = fields.comment.value.trim();
    if (filmChanged()) {
      Object.assign(data, { film: fields.film.value, film_iso: fields.film_iso.value, film_format: fields.format.value });
      const label = typedLabel(fields.film, fields.film_iso, fields.format);
      if (fields.scope?.value === 'all') {
        if (!confirm(`Change “${item.film}” to “${label}” for ${scope}?`)) return;
        data.everywhere = [positions, records.length];
      }
    }
    run(form.querySelector('.primary'), async () => {
      try {
        await api('films/edit', data);
      } catch (error) {
        if (!error.merge) throw error;
        const joins = data.everywhere ? `${scope} will` : stock ? 'This position will' : 'This roll will';
        const sums = data.everywhere || stock ? ' Stock with the same note will be added together.' : '';
        if (!confirm(`“${error.merge}” is already a saved film. ${joins} join it.${sums} This cannot be undone.`)) return;
        await api('films/edit', { ...data, merge: error.merge });
      }
      editor.close();
      await reload();
      notify('Changes saved.');
    });
  };
  const showConfirmation = (failure) => {
    const target = stock ? `stock/${item.id}` : `rolls/${item.id}`;
    const files = deletionEffect(item);
    const message = failure ? 'One film will move to Failed.' : stock ? 'This cannot be undone.' : `${files} This cannot be undone.`;
    confirmation.innerHTML = `<p>${message}</p>
      ${failure ? '<label>What happened?<input name="reason" maxlength="512" placeholder="Optional"></label>' :
        item.quantity > 1 ? `<label>Quantity to delete<select name="quantity"><option value="1">One film</option><option value="${item.quantity}">All ${item.quantity} films</option></select></label>` : ''}
      <div class="actions"><button type="button">Back</button>
        <button class="primary">${failure ? 'Mark as failed' : 'Delete'}</button></div>`;
    editor.querySelector('h2').textContent = failure ? 'Mark as failed' : stock ? 'Delete film' : 'Delete roll';
    editor.querySelector('.step').hidden = false;
    form.hidden = true;
    confirmation.hidden = false;
    editor.querySelector('.error').textContent = '';
    confirmation.querySelector('[type=button]').onclick = () => {
      editor.querySelector('h2').textContent = title;
      editor.querySelector('.step').hidden = stock;
      editor.querySelector('.error').textContent = '';
      confirmation.hidden = true;
      form.hidden = false;
      form.querySelector(failure ? '[data-act="fail"]' : '[data-act="delete"]').focus();
    };
    (confirmation.elements.reason || confirmation.querySelector('[type=button]')).focus();
    confirmation.onsubmit = (event) => {
      event.preventDefault();
      const data = failure ? { failed_comment: confirmation.elements.reason.value } :
        stock ? { quantity: Number(confirmation.elements.quantity?.value || 1), expected: item.quantity } : { revision: item.revision };
      run(confirmation.querySelector('.primary'), async () => {
        await api(`${target}/${failure ? 'fail' : 'delete'}`, data);
        editor.close();
        await reload();
        notify(failure ? 'One film moved to Failed.' : 'Deleted.');
      });
    };
  };
  form.querySelector('[data-act="delete"]').onclick = () => showConfirmation(false);
  const fail = form.querySelector('[data-act="fail"]');
  if (fail) fail.onclick = () => showConfirmation(true);
  editor.showModal();
}

function renderShelf() {
  const list = $('#positions');
  const available = shelf.stock.filter((item) => !item.failed);
  $('#shelf-count').textContent = padded(pieces(available));
  list.replaceChildren(...available.map(stockCard));
  if (!available.length) list.innerHTML = '<li class="empty">No film in stock. Choose ＋ Add film to stock it.</li>';
}

function stockCard(item) {
  const li = document.createElement('li');
  const film = filmOf(item.film);
  const state = item.failed ? 'failed' : 'in stock';
  li.innerHTML = `<div class="card">
    <div class="card-head"><h2>${esc(film.name)}</h2></div>
    <div class="stock-facts">${filmFacts(film)}
      <span class="count" aria-label="${item.quantity} ${state}">×${item.quantity}</span></div>
    ${item.comment ? `<p class="step">${esc(item.comment)}</p>` : ''}
    ${item.failed ? `<p class="step">${['Never loaded', esc(item.failed_comment || '')].filter(Boolean).join(' · ')}</p>` : ''}
    <div class="card-actions">
      ${item.failed ? '<button class="primary" data-act="restore">Restore one film</button>' : `
        <button class="primary" data-act="load">Load into camera</button>
        <button data-act="restock" aria-label="Add one ${esc(item.film)}">+1</button>`}
      <button data-act="edit" aria-label="Edit ${esc(item.film)}">Edit</button>
    </div></div>
    ${item.failed ? '' : `<form class="load" hidden>
      <label>Camera<input name="camera" list="cameras" required maxlength="512"></label>
      <label>Date loaded<input name="loaded_at" type="date" required value="${today()}"></label>
      ${exposureField()}
      <div class="lenses" hidden></div>
      ${item.comment ? '<label class="check"><input name="keep_comment" type="checkbox" checked>Keep the note</label>' : ''}
      <p class="step">${item.quantity === 1 ? 'This is the last film in this position.' : `${plural(item.quantity - 1, 'film')} will remain in stock.`}</p>
      <div class="actions"><button class="primary">Load 1 film</button><button type="button">Cancel</button></div></form>`}`;
  li.querySelector('[data-act="edit"]').onclick = () => editCard(item);
  if (item.failed) {
    const restore = li.querySelector('[data-act="restore"]');
    restore.onclick = () => {
      if (item.failed_comment && !confirm('Restore one film? Its failure reason will be removed.')) return;
      shelfAction(restore, async () => loadShelf(await api(`stock/${item.id}/restore`, {})));
    };
    return li;
  }
  const open = (form) => openCardForm(li.parentElement, li, form);
  const cancel = li.querySelector('.load [type=button]');
  cancel.onclick = () => {
    open(cancel.form);
    li.querySelector('[data-act="load"]').focus();
  };
  const loadForm = li.querySelector('.load');
  const request_id = crypto.randomUUID();
  const load = () => {
    open(loadForm);
    if (!loadForm.hidden) track('section_opened', { section: 'load' });
  };
  li.querySelector('[data-act="load"]').onclick = load;
  li.querySelector('[data-act="restock"]').onclick = (e) =>
    shelfAction(e.target, async () => loadShelf(await api('stock/' + item.id, { restock: 1 })));
  loadForm.onsubmit = (e) => {
    e.preventDefault();
    shelfAction(loadForm.querySelector('.primary'), async () => {
      const keepNote = loadForm.elements.keep_comment;
      const roll = await saving('stock', () =>
        api(`stock/${item.id}/load`, {
          camera: loadForm.elements.camera.value,
          loaded_at: loadForm.elements.loaded_at.value,
          exposure_index: loadForm.elements.exposure_index.value,
          keep_comment: keepNote ? keepNote.checked : true,
          lenses: checkedLenses(loadForm),
          request_id,
        }),
      );
      keep(roll);
      await loadShelf();
      notice = `Loaded into ${roll.camera}. ${shelf.stock.find((s) => s.id === item.id)?.quantity || 0} left in stock.`;
      location.hash = roll.id;
    });
  };
  return li;
}

// Menus close on a click elsewhere, like the native ones, and on Escape.
document.addEventListener('click', (event) => {
  for (const menu of document.querySelectorAll('details.menu[open]'))
    if (!menu.contains(event.target)) menu.open = false;
});
// Tab out of these menus closes them: left open, they cover what gets the focus.
for (const menu of document.querySelectorAll('#add-menu, #settings-menu'))
  menu.addEventListener('focusout', (event) => {
    if (event.relatedTarget && !menu.contains(event.relatedTarget)) menu.open = false;
  });
$('#settings-menu').ontoggle = (event) => {
  if (event.target.open) track('settings_menu_opened');
};
document.addEventListener('keydown', (event) => {
  const menu = event.key === 'Escape' && document.querySelector('details.menu[open]');
  if (!menu) return;
  menu.open = false;
  menu.querySelector('summary').focus();
});

document.addEventListener(
  'error',
  (event) => {
    if (event.target.matches?.('img')) {
      const note = document.createElement('div');
      note.className = 'missing';
      note.textContent = 'Unable to read contact sheet.';
      event.target.replaceWith(note);
    }
  },
  true,
);

function entry(roll) {
  return `<a class="entry" href="#${roll.id}">${sheet(roll)}
    <div class="line"><h2>${esc(roll.name)}</h2>${loadedOn(roll)}</div>
    <p class="technical">${[roll.camera, roll.lenses.map(lensText).join(', '), roll.film].filter(Boolean).map(esc).join('<b>/</b>')}</p>
    <div class="tags">${roll.keywords.map((t) => `<span>${esc(t)}</span>`).join('')}</div></a>`;
}

function browse() {
  const selects = [...filters.children];
  selects.forEach((s) => s.classList.toggle('active', Boolean(s.value)));
  const found = archived().filter(
    (r) => matchesQuery(r, query.value) && selects.every((s) => !s.value || values(r, s.name).includes(s.value)),
  );
  matches = found.length;
  $('#count').textContent = String(matches).padStart(2, '0');
  const groups = new Map();
  for (const roll of found) {
    const keys = group.value ? values(roll, group.value) : [''];
    for (const key of keys.length ? keys : ['Untagged']) {
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(roll);
    }
  }
  $('#results').innerHTML =
    [...groups]
      .map(
        ([name, items]) =>
          (name ? `<h3>${esc(group.value === 'lenses' ? lensText(name) : name)}</h3>` : '') + `<div class="grid">${items.map(entry).join('')}</div>`,
      )
      .join('') ||
    `<p class="empty">${archived().length ? 'No matching rolls. Try another search or filter.' : rolls.length ? 'Nothing is archived yet. Your rolls are in the <a href="#fridge">Fridge</a>.' : 'Your archive is empty. Add a roll to begin.'}</p>`;
}

function showRoll(roll, typed) {
  if (!detail.hidden) showSection(isArchived(roll) ? '#' : '#fridge', false);
  const metadata = {
    Date: roll.loaded_at,
    Camera: roll.camera,
    Lenses: roll.lenses.map(lensText).join(', '),
    'Film stock': roll.film,
    EI: roll.exposure_index,
    'Why it failed': roll.failed_comment,
    Note: roll.comment,
    Features: roll.features.join(', '),
    Original: roll.original_source,
    'Original status': roll.original_status,
    'Digital copy': roll.digital_copy,
  };
  detail.innerHTML = `<div class="bar"><h1>${esc(roll.name)}</h1><div class="roll-status"></div>
    ${roll.sheet ? '<div class="zoom"><button aria-label="Zoom out">−</button><span>100%</span><button aria-label="Zoom in">+</button></div>' : ''}</div>
    <div class="viewer" tabindex="0">${sheet(roll)}</div>
    <div class="info"><dl>${Object.entries(metadata)
      .filter(([, v]) => v && v !== 'unknown')
      .map(([k, v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`)
      .join('')}</dl>
    <div><div class="tags"></div><form class="tag-form"><input aria-label="New tag" placeholder="Add a tag" required maxlength="512"><button>Add tag</button></form>
    <div class="actions">${
      remote
        ? `<button data-act="attach">${roll.sheet ? 'Replace' : 'Add'} contact sheet</button>`
        : !roll.scans
          ? '<button data-act="scans">Add scans</button>'
        : roll.status !== 'failed' && !(isArchived(roll) && roll.sheet)
          ? `<button data-act="sheet">${roll.sheet ? 'Rebuild' : 'Build'} contact sheet</button>`
          : ''
    }<button data-act="edit">Edit roll</button></div>
    <div class="attach" hidden><div></div>
      <form><p class="technical"></p><img class="attach-preview" alt="Contact sheet preview" hidden>
        <button class="primary">${remote ? 'Save contact sheet' : 'Add scans'}</button></form></div>
    <form class="edit fields" hidden>
      <label>Roll name<input name="name" maxlength="512" placeholder="${esc(roll.name)}"></label>
      <label>Date loaded<input name="loaded_at" type="date" required></label>
      <label>Film stock<input name="film" list="films" required maxlength="512"></label>
      <label class="film-new" hidden>ISO<input name="film_iso" required disabled maxlength="32"><small>Single value or range, e.g. 200 or 100–400.</small></label>
      <label class="film-new" hidden>Format<select name="film_format" required disabled></select></label>
      <label>Camera<input name="camera" list="cameras" required maxlength="512"></label>
      <div class="lenses" hidden></div>
      ${exposureField()}
      <label>Note<input name="comment" maxlength="512"></label>
      <label>Tags<input name="keywords" placeholder="Separate with commas"></label>
      <label>Features<input name="features" placeholder="Separate with commas"></label>
      <label>Original<input name="original_source" maxlength="512"></label>
      <label>Original status<input name="original_status" maxlength="512"></label>
      <label>Digital copy<input name="digital_copy" maxlength="512"></label>
      <div class="actions"><button class="primary">Save roll</button><button type="button" data-act="delete">Delete roll</button></div></form></div></div>`;
  const img = $('.viewer img');
  if (img) {
    function zoom() {
      const large = img.classList.toggle('large');
      $('.zoom span').textContent = large ? '200%' : '100%';
      $('.zoom button').disabled = !large;
      $('.zoom button:last-child').disabled = large;
    }
    $('.zoom button').disabled = true;
    $('.zoom button:last-child').onclick = $('.zoom button').onclick = img.onclick = zoom;
  }
  const form = $('#detail .tag-form');
  function update(button, value, remove) {
    run(button, async () => {
      Object.assign(roll, await api('tags/' + roll.id, { value, remove }));
      form.reset();
      tags();
      setupFilters();
    });
  }
  function tags() {
    const list = $('#detail .tags');
    list.replaceChildren();
    for (const value of roll.keywords) {
      const button = document.createElement('button');
      button.textContent = value + ' ×';
      button.setAttribute('aria-label', 'Remove ' + value);
      button.onclick = () => update(button, value, true);
      list.append(button);
    }
  }
  tags();
  form.onsubmit = (e) => {
    e.preventDefault();
    update(form.querySelector('button'), form.querySelector('input').value, false);
  };
  const change = (button, path, data) =>
    run(button, async () => {
      keep(await api(`rolls/${roll.id}${path}`, data));
      if (data.film_iso) await loadShelf(); // the new film joins the suggestions
      const now = rolls.find((r) => r.id === roll.id);
      showRoll(now);
      if (now.notice) notify(now.notice);
    });
  statusControl(
    $('#detail .roll-status'),
    roll,
    async (status, failed_comment) => {
      try {
        keep(await api(`rolls/${roll.id}/status`, { status, expected: roll.status, failed_comment }));
      } catch (error) {
        if (error.status !== 409) throw error;
        // Changed elsewhere meanwhile: show the roll as it is now, with what was typed.
        ({ rolls } = await api('rolls'));
        setupFilters();
        const now = rolls.find((r) => r.id === roll.id);
        error.message = `This roll changed meanwhile: it is ${statusTitle(now.status)} now. Check and try again.`;
        const again = now.next.includes('failed') && failed_comment;
        showRoll(now, again);
        if (!again) $('#detail .status summary').focus();
        throw error;
      }
      showRoll(rolls.find((r) => r.id === roll.id));
      $('#detail .status summary').focus({ preventScroll: true });
    },
    typed,
  );
  const editForm = $('#detail .edit'),
    attach = $('#detail .attach'),
    attachForm = attach.querySelector(':scope > form'),
    attachSave = attachForm.querySelector('.primary'),
    attachButton = $('#detail [data-act="attach"], #detail [data-act="scans"]');
  let attached;
  if (attachButton) attachButton.onclick = () => (attach.hidden = !attach.hidden);
  uploadArea(attach.firstElementChild, {
    button: attachSave,
    read: remote ? readScans : async (path) => ({ ...(await api('scans', { path })), path, notes: [path] }),
    done(selection) {
      if (remote) {
        // The sheet shows the roll as it is now; later edits keep this title until it is replaced.
        const canvas = drawSheet(selection.thumbs, sheetTitle(roll.loaded_at, roll.film, roll.camera));
        const preview = attachForm.querySelector('img');
        preview.src = canvas.toDataURL('image/jpeg', 0.7);
        preview.hidden = false;
        if (!isArchived(roll) && roll.status !== 'failed')
          attachForm.querySelector('.technical').textContent = 'Saving moves the roll to the archive';
        attached = canvas;
      } else attached = selection.path;
    },
  });
  attachForm.onsubmit = (e) => {
    e.preventDefault();
    if (!remote) return change(attachSave, '/scans', { path: attached });
    run(attachSave, async () => {
      try {
        keep(await saving('attach', async () => api(`rolls/${roll.id}/sheet`, { image: await sheetData(attached), seen: seen(roll) })));
      } catch (error) {
        if (error.status === 409) {
          await reload();
          showRoll(rolls.find((r) => r.id === roll.id));
        }
        throw error;
      }
      showRoll(rolls.find((r) => r.id === roll.id));
    });
  };
  const sheetButton = $('#detail [data-act="sheet"]');
  if (sheetButton) sheetButton.onclick = () => change(sheetButton, '/sheet', {});
  // Only changed fields are sent, so edits made meanwhile in the CLI stay.
  const initial = {
    name: roll.custom_name,
    loaded_at: roll.loaded_at,
    film: roll.film,
    camera: roll.camera,
    exposure_index: String(roll.exposure_index ?? ''),
    comment: roll.comment,
    keywords: roll.keywords.join(', '),
    features: roll.features.join(', '),
    original_source: roll.original_source,
    original_status: roll.original_status,
    digital_copy: roll.digital_copy,
  };
  // Tag changes made beside the open form update roll.keywords; the form keeps what it showed.
  const shown = { keywords: [...roll.keywords], features: [...roll.features] };
  for (const [name, value] of Object.entries(initial)) editForm.elements[name].value = value;
  syncFilm(editForm);
  syncLenses(editForm, roll.lenses);
  $('#detail [data-act="delete"]').onclick = (event) => {
    const files = deletionEffect(roll);
    if (!confirm(`Delete “${roll.name}” · ${roll.film}? ${files} This cannot be undone.`)) return;
    run(event.target, async () => {
      await api(`rolls/${roll.id}/delete`, { revision: roll.revision });
      await reload();
      location.replace(isArchived(roll) ? '#' : '#fridge');
    });
  };
  $('#detail [data-act="edit"]').onclick = () => (editForm.hidden = !editForm.hidden);
  editForm.onsubmit = (e) => {
    e.preventDefault();
    const changes = {};
    for (const [name, value] of Object.entries(initial)) {
      const current = editForm.elements[name].value.trim();
      if (current === value) continue;
      if (name === 'keywords' || name === 'features') {
        changes[name] = current.split(',').filter((v) => v.trim());
        changes[name + '_seen'] = shown[name];
      } else changes[name] = current;
    }
    const lenses = checkedLenses(editForm);
    if ([...lenses].sort().join('\n') !== [...roll.lenses].sort().join('\n')) changes.lenses = lenses;
    if (changes.film && !editForm.elements.film_iso.disabled) {
      changes.film_iso = editForm.elements.film_iso.value;
      changes.film_format = editForm.elements.film_format.value;
    }
    change(editForm.querySelector('.primary'), '', changes);
  };
}

// The section in the header. A page inside a section, such as a roll, is not the page of the link.
function showSection(href, exact) {
  for (const link of document.querySelectorAll('header nav a'))
    if (link.getAttribute('href') === href) link.setAttribute('aria-current', exact ? 'page' : 'true');
    else link.removeAttribute('aria-current');
}

function route() {
  const renamed = { shelf: 'fridge', cameras: 'equipment' }[location.hash.slice(1)]; // links from before the renames
  if (renamed) history.replaceState(null, '', '#' + renamed);
  const id = location.hash.slice(1);
  const [rollId, action] = id.split('/');
  const roll = rolls.find((r) => r.id === rollId);
  importer.hidden = id !== 'add';
  fridgeView.hidden = id !== 'fridge';
  newRoll.hidden = id !== 'new';
  equipmentView.hidden = id !== 'equipment';
  cameraView.hidden = !id.startsWith('camera/');
  lensView.hidden = !id.startsWith('lens/');
  detail.hidden = !roll;
  archive.hidden =
    !!roll || !importer.hidden || !fridgeView.hidden || !newRoll.hidden || !equipmentView.hidden || !cameraView.hidden || !lensView.hidden;
  $('#add-menu').open = false;
  const inEquipment = [equipmentView, cameraView, lensView].some((view) => !view.hidden);
  if (!roll) showSection(inEquipment ? '#equipment' : fridgeView.hidden ? '#' : '#fridge', !archive.hidden || !fridgeView.hidden || !equipmentView.hidden);
  notify(archive.hidden ? notice : warnings.join(' '));
  notice = '';
  const section = roll ? 'roll' : !cameraView.hidden ? 'camera' : !lensView.hidden ? 'lens' : { fridge: id, equipment: id, add: 'import' }[id];
  if (section) track('section_opened', { section });
  if (roll) {
    showRoll(roll);
    if (action === 'attach') {
      history.replaceState(null, '', '#' + roll.id);
      const button = detail.querySelector('[data-act="attach"], [data-act="scans"]');
      button?.click();
      detail.querySelector('.attach summary')?.focus();
    }
  } else if (!fridgeView.hidden) {
    renderRolls();
    loadShelf().catch((error) => notify(error.message));
  }
  else if (!equipmentView.hidden) {
    renderEquipment();
    loadShelf().catch((error) => notify(error.message));
  } else if (!cameraView.hidden) {
    renderCamera();
    loadShelf().catch((error) => notify(error.message));
  } else if (!lensView.hidden) {
    $('#lens-about').replaceChildren(); // a form left open belongs to the page before
    renderLens();
    loadShelf().catch((error) => notify(error.message));
  } else if (!newRoll.hidden) openLoad();
  else if (!archive.hidden) browse();
  else if (!importer.hidden) {
    confirmForm.reset();
    requestId = crypto.randomUUID();
    scanSet = null;
    suggestDate();
    syncFilm(confirmForm);
    syncLenses(confirmForm, []);
    let suggested; // a name taken from the folder follows the selection; a typed one stays
    uploadArea($('#scans'), {
      button: confirmForm.querySelector('.primary'),
      read: remote ? readScans : previewFolder,
      done(selection) {
        scanSet = selection;
        const { name } = confirmForm.elements;
        if (selection.folder && (!name.value.trim() || name.value === suggested)) name.value = suggested = selection.folder;
        if (!remote) $('#sample').src = selection.image;
        showImport();
      },
    });
    openImport();
    $('#destination').textContent = remote ? '' : 'Archive · ' + root;
  }
  if (!roll || action !== 'attach') window.scrollTo(0, 0);
}

$('#add-film').onclick = (e) => {
  const form = $('#stock-add');
  form.hidden = !form.hidden;
  e.target.setAttribute('aria-expanded', String(!form.hidden));
  if (!form.hidden) form.elements.film.focus();
};
for (const button of document.querySelectorAll('#equipment .add')) {
  const form = $('#' + button.getAttribute('aria-controls'));
  button.onclick = () => {
    form.hidden = !form.hidden;
    button.setAttribute('aria-expanded', String(!form.hidden));
    if (!form.hidden) form.elements[0].focus();
  };
  form.onsubmit = (e) => {
    e.preventDefault();
    run(form.querySelector('.primary'), async () => {
      const data = Object.fromEntries(new FormData(form));
      if (form.querySelector('.mount')) Object.assign(data, mountData(form));
      if (form.id === 'camera-add') Object.assign(data, { interchangeable: form.elements.interchangeable.checked, new: true });
      const result = await api(form.dataset.api, data);
      form.reset(); // first: loadShelf keeps what an add form holds
      await loadShelf(result);
      if (form.id === 'camera-add') syncMount(form);
      form.hidden = true;
      button.setAttribute('aria-expanded', 'false');
    });
  };
}
$('#camera-add').elements.interchangeable.onchange = (e) => syncMount(e.target.form);
$('#stock-add').onsubmit = (e) => {
  e.preventDefault();
  const form = e.target;
  shelfAction(form.querySelector('button'), async () => {
    const data = Object.fromEntries(new FormData(form));
    await loadShelf(await api('stock', { ...data, quantity: Number(data.quantity) }));
    form.reset();
    syncFilm(form);
    form.hidden = true;
    $('#add-film').setAttribute('aria-expanded', 'false');
  });
};
// Shows only the fields the chosen film needs. Disabled ones are neither checked nor sent.
function showFields(form, film) {
  const off = (selector, hidden) => {
    const part = form.querySelector(selector);
    part.hidden = hidden;
    for (const field of part.matches('fieldset') ? [part] : part.querySelectorAll('input')) field.disabled = hidden;
  };
  off('.new-film', !!film);
  off('.keep-note', !film?.quantity || !film.comment);
}
function openLoad() {
  const form = $('#manual');
  form.hidden = true;
  form.elements.loaded_at.value ||= today();
  requestId = crypto.randomUUID();
  let opened;
  const choice = (loadFilm = filmChoice($('#load-film'), {
    first: 'fridge',
    fridge: ['Choose from Fridge', 'Takes one film from your stock.'],
    fresh: ['New film', 'Not in the Fridge. The stock stays as it is.'],
    groups: ['available'],
    empty: 'No film in the Fridge. <a href="#fridge">Add film there</a> or choose New film.',
    changed() {
      form.hidden = choice.from === 'fridge' && !choice.film;
      showFields(form, choice.film);
      // The same two starts as before this page had both: a new film, or one chosen in the Fridge.
      const start = form.hidden ? '' : choice.film ? 'load' : 'new';
      if (start && start !== opened) track('section_opened', { section: start });
      opened = start;
    },
  }));
  loadShelf()
    .catch((error) => notify(error.message))
    .then(() => newRoll.hidden || choice !== loadFilm || choice.start(shelf.stock.some((item) => !item.failed) ? 'fridge' : 'new'));
}
$('#manual').onsubmit = (e) => {
  e.preventDefault();
  const form = e.target,
    { film } = loadFilm;
  run(form.querySelector('.primary'), async () => {
    const values = { ...Object.fromEntries(new FormData(form)), lenses: checkedLenses(form), request_id: requestId };
    if (film) values.keep_comment = form.elements.keep_comment.checked;
    const roll = keep(
      await savingFilm(loadFilm, film ? 'stock' : 'manual', () => api(film ? `stock/${film.id}/load` : 'rolls', values)),
    );
    form.reset();
    syncFilm(form);
    syncLenses(form, []);
    loadShelf().catch(() => {}); // the new film joins the suggestions
    location.hash = roll.id;
  });
};
// rl web: checks a folder on this computer and draws its preview on the server.
async function previewFolder(path) {
  const data = await api('preview', { path });
  return {
    ticket: data.ticket,
    image: 'data:image/jpeg;base64,' + data.image,
    count: data.count,
    folder: data.name,
    notes: [data.in_place ? 'Index in place' : 'Copy scans to archive', data.skipped.length && 'Unreadable: ' + data.skipped.join(', ')],
  };
}
// A roll imported without the date it was loaded gets the date of the import.
const importDate = () => confirmForm.elements.loaded_at.value || today();
// A roll without a name is shown by its date.
const suggestDate = () => (confirmForm.elements.name.placeholder = importDate());
// A roll in the Fridge, which the scans are added to; a film in stock becomes a new roll.
const existing = () => (importFilm.film && !importFilm.film.quantity ? importFilm.film : null);
const seen = ({ status, loaded_at, film, camera }) => ({ status, loaded_at, film, camera });
const importTitle = () => {
  const roll = existing();
  return roll
    ? sheetTitle(roll.loaded_at, roll.film, roll.camera)
    : sheetTitle(importDate(), importFilm.film?.film || filmLabel(confirmForm), confirmForm.elements.camera.value);
};
function openImport() {
  const host = $('#import-film');
  host.hidden = !remote;
  // rl web saves a roll before its contact sheet, so it cannot promise to take a film only with one.
  if (!remote) importFilm = { from: 'new', film: null };
  else {
    importFilm = filmChoice(host, {
      first: 'new',
      fresh: ['New roll', 'Not in Roll yet. The Fridge stays as it is.'],
      fridge: ['Choose from Fridge', 'In a camera, in processing or unused film.'],
      groups: ['loaded', 'processing', 'available'],
      empty: 'Nothing in the Fridge yet. Choose New roll to import these scans.',
      changed: showImport,
    });
    importFilm.start('new');
  }
  showImport();
}
function showImport() {
  if (!importFilm) return; // the choice is being made
  const { from, film } = importFilm,
    roll = existing(),
    missing = from === 'fridge' && !film;
  confirmForm.hidden = !scanSet || missing;
  $('#choose-film').textContent = scanSet && missing ? 'Choose the film these scans are from.' : '';
  showFields(confirmForm, film);
  const own = confirmForm.querySelector('.roll-fields');
  own.hidden = own.disabled = !!roll;
  const about = roll && { Name: roll.custom_name, Date: roll.loaded_at, Camera: roll.camera, Lenses: roll.lenses.map(lensText).join(', '), 'Film stock': roll.film, Note: roll.comment };
  confirmForm.querySelector('dl').innerHTML = Object.entries(about || {})
    .filter(([, value]) => value)
    .map(([name, value]) => `<dt>${name}</dt><dd>${esc(value)}</dd>`)
    .join('');
  confirmForm.querySelector(':scope .fields > .step').textContent = roll
    ? `Saving ${roll.sheet ? 'replaces its contact sheet and ' : ''}moves this roll to the Archive. Its details stay as they are; change them later with Edit roll.`
    : film
      ? `Takes ${film.quantity === 1 ? 'the last film' : `one film of ${film.quantity}`} from the Fridge when the contact sheet is saved.`
      : '';
  if (remote && !confirmForm.hidden) previewSheet();
}
let previewQueued = false;
function previewSheet() {
  previewQueued = false;
  if (!scanSet) return; // the page was left before this frame
  $('#sample').src = drawSheet(scanSet.thumbs, importTitle()).toDataURL('image/jpeg', 0.7);
}
confirmForm.oninput = () => {
  suggestDate();
  if (remote && !confirmForm.hidden && !previewQueued) previewQueued = requestAnimationFrame(previewSheet);
};
confirmForm.onsubmit = (e) => {
  e.preventDefault();
  run($('#confirm .primary'), async () => {
    const values = { ...Object.fromEntries(new FormData(confirmForm)), loaded_at: importDate(), lenses: checkedLenses(confirmForm) };
    const { film } = importFilm,
      into = existing();
    const roll = await savingFilm(importFilm, into ? 'attach' : 'import', async () => {
      if (!remote) return api('import', { ticket: scanSet.ticket, ...values });
      const image = await sheetData(drawSheet(scanSet.thumbs, importTitle()));
      if (into) return api(`rolls/${into.id}/sheet`, { image, seen: seen(into) });
      if (film) values.keep_comment = confirmForm.elements.keep_comment.checked;
      return api(film ? `stock/${film.id}/import` : 'import', { ...values, image, request_id: requestId });
    });
    keep(roll);
    loadShelf().catch(() => {}); // a new film joins the suggestions
    query.value = '';
    filters.replaceChildren();
    setupFilters();
    location.replace('#' + roll.id);
  });
};
// A search counts once typing has stopped, not on every key.
let searchTimer,
  searched = '';
query.oninput = () => {
  browse();
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => {
    const text = query.value.trim();
    if (text && text !== searched) track('archive_searched', { tool: 'search', found: matches > 0 });
    searched = text;
  }, 2000);
};
filters.onchange = group.onchange = ({ target }) => {
  browse();
  if (!target.value) return;
  const grouped = target === group;
  // The name of the field: for a filter never its value.
  track('archive_searched', { tool: grouped ? 'group' : 'filter', field: grouped ? group.value : target.name, found: matches > 0 });
};
function showAnalytics() {
  $('#consent').hidden = analytics !== 'ask';
  $('#usage').hidden = !analytics;
  $('#usage button').textContent = analytics === 'on' ? 'on' : 'off';
}
$('#usage button').onclick = () => {
  $('#consent').hidden = false;
  $('#consent-title').focus();
};
for (const button of document.querySelectorAll('#consent button'))
  button.onclick = () =>
    run(button, async () => {
      ({ analytics } = await api('analytics', { allow: button.value === 'yes' }));
      showAnalytics();
    });
window.onhashchange = route;
document.addEventListener('input', (e) => {
  if (e.target.name === 'camera' && e.target.form?.querySelector('.lenses')) syncLenses(e.target.form);
});
// Every film form tells saved films from new ones by this list, so load it on any page.
loadShelf().catch((error) => notify(error.message));
api('rolls')
  .then((data) => {
    ({ rolls, root, warnings, remote, analytics } = data);
    showAnalytics();
    $('#settings-menu').hidden = !remote; // Sign out is all it has so far
    setupFilters();
    route();
    if (fridgeView.hidden) loadShelf().catch(() => {}); // fills the film and camera suggestions
  })
  .catch((error) => {
    notify(error.message);
    $('#results').replaceChildren();
  });
