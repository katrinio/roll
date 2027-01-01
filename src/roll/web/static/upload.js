// The area where scans are chosen: the same on the import page and on a roll page.
// rl serve reads the files in this browser; rl web takes a folder by the picker or by its path.
let reading; // one selection is read at a time: a newer one, or another area, stops it
const scanCount = (n) => `${n} ${n === 1 ? 'scan' : 'scans'}`;

// read(choice, report, signal) turns files or a path into { count, folder, notes, … }.
// done(selection) gets it only when it can be used: a cancelled or failed choice keeps the one before.
// button saves the selection, so it waits while another one is read.
function uploadArea(host, { read, done, button }) {
  reading?.abort();
  const other = remote ? 'Select files' : 'Enter folder path';
  // Browsers without a folder picker, such as iOS before 18.4, ignore webkitdirectory and
  // offer files instead. Those are read like any other files.
  host.className = 'upload';
  host.innerHTML = `<div class="choose"><p class="picked" role="status"></p>
      <details class="menu"><summary class="primary">Upload scans</summary>
        <div><button type="button">Select folder</button><button type="button">${other}</button></div></details></div>
    <p class="problem" role="alert"></p>
    ${
      remote
        ? `<input type="file" webkitdirectory multiple hidden>
    <input type="file" multiple accept=".jpg,.jpeg,.tif,.tiff,image/jpeg,image/tiff" hidden>`
        : '<form hidden><label>Folder path<input name="path" placeholder="/path/to/scans" required></label><button class="primary">Use folder</button></form>'
    }
    <p class="notes"></p>
    <p class="hint">Select a folder${remote ? ' or all' : ' with'} the frames you want to include in your contact sheet.</p>
    <p class="technical">${remote ? 'JPEG · TIFF' : 'JPEG · PNG · TIFF'}</p>
    <p class="notes">${remote ? 'Original scans stay on your device. Only the contact sheet is uploaded.' : 'Original scans are not changed.'}</p>`;
  const part = (selector) => host.querySelector(selector);
  const picked = part('.picked'),
    problem = part('.problem'),
    menu = part('.menu'),
    summary = part('summary'),
    form = part('form');
  const [folderButton, otherButton] = menu.querySelectorAll('button');
  let selection;

  async function choose(choice) {
    if (menu.inert) return; // the server keeps one preview, so folders are checked in turn
    reading?.abort();
    const { signal } = (reading = new AbortController());
    const report = (text) => (picked.textContent = text);
    problem.textContent = '';
    button.disabled = true;
    picked.ariaBusy = 'true'; // a screen reader hears the result, not every scan
    menu.inert = !remote;
    report('Working…');
    try {
      const found = await read(await choice, report, signal);
      if (signal.aborted) return;
      done(found);
      selection = found;
      if (form) form.hidden = true;
    } catch (error) {
      if (signal.aborted) return;
      problem.textContent = selection
        ? `${error.message.replace(/\.$/, '')}. Still using the previous selection: ${scanCount(selection.count)}.`
        : error.message;
    }
    menu.inert = false;
    picked.ariaBusy = 'false';
    button.disabled = !selection;
    report(selection ? [scanCount(selection.count), selection.folder].filter(Boolean).join(' · ') : '');
    if (!selection) return;
    host.classList.add('chosen');
    summary.textContent = 'Change selection';
    part('.notes').textContent = selection.notes.filter(Boolean).join(' · ');
    part('.hint').hidden = true;
  }

  button.disabled = true;
  // Runs before the action of the item, which may move the focus on.
  const close = (e) => {
    if (!e.target.closest('button')) return;
    menu.open = false;
    summary.focus();
  };
  menu.addEventListener('click', close, true);
  if (!remote) {
    folderButton.onclick = () => choose(api('pick', {}));
    otherButton.onclick = () => {
      form.hidden = false;
      form.elements.path.focus();
    };
    form.onsubmit = (e) => {
      e.preventDefault();
      choose(form.elements.path.value);
    };
    return;
  }
  const [folderInput, filesInput] = host.querySelectorAll('input');
  folderButton.onclick = () => folderInput.click();
  otherButton.onclick = () => filesInput.click();
  for (const input of [folderInput, filesInput])
    input.onchange = () => {
      const files = [...input.files];
      input.value = ''; // so the same files can be chosen again
      if (files.length) choose(files); // some browsers report a cancelled choice as no files
    };
}

// rl serve: reads the scans into thumbnails and says how it went.
async function readScans(chosen, report, signal) {
  const { files, others } = sheetScans(chosen);
  if (!files.length) {
    track('sheet_prepared', { outcome: 'no_files' });
    throw Error('No JPEG or TIFF scans in this selection.');
  }
  const { thumbs, skipped, unconverted } = await sheetThumbs(files, (i, n) => report(`Reading scan ${i + 1} of ${n}…`), signal);
  // A big JPEG cannot be stopped midway; its result must not replace the newer selection.
  if (signal.aborted) throw new DOMException('The selection was replaced.', 'AbortError');
  const tiffs = files.filter(isTiff).length;
  track('sheet_prepared', {
    outcome: thumbs.length ? 'ready' : 'unreadable',
    format: !tiffs ? 'jpeg' : tiffs === files.length ? 'tiff' : 'mixed',
  });
  if (!thumbs.length) throw Error('No readable scans. ' + (skipped.length ? 'Unreadable: ' + skipped.join(', ') : 'Check the files.'));
  const more = others.length > 5 ? ` and ${others.length - 5} more` : '';
  return {
    thumbs,
    count: thumbs.length,
    folder: (files[0].webkitRelativePath || '').split('/')[0],
    notes: [
      others.length && 'Skipped, not JPEG or TIFF: ' + others.slice(0, 5).join(', ') + more,
      skipped.length && 'Unreadable: ' + skipped.join(', '),
      unconverted.length && 'Colour profile not applied, colours may differ: ' + unconverted.join(', '),
    ],
  };
}
