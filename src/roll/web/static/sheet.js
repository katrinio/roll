// Contact sheets drawn in the browser for rl serve, with the layout of sheets.render in
// Python: 6 columns of 480×320 cells, 14 px gaps, a title, file names, background #191919.
// Scans are read only here; the server receives the finished JPEG.
const SHEET = { columns: 6, width: 480, height: 320, gap: 14, font: '"DejaVu Sans", Arial, sans-serif' };
const SHEET_MAX_BYTES = 15 * 2 ** 20; // the server limit
const naturalOrder = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' });
const isTiff = (file) => /\.tiff?$/i.test(file.name);
// tiff.js sits next to this file, in the same versioned asset folder.
const TIFF_WORKER = new URL('tiff.js', document.currentScript.src);
const TIFF_TIMEOUT = 5 * 60 * 1000;

// The same choice of files as sheets.sources, without PNG: JPEG and TIFF, no hidden files or folders.
// others: the names of visible files that are not scans.
function sheetScans(fileList) {
  const visible = [...fileList]
    .map((file) => {
      const path = (file.webkitRelativePath || file.name).split('/');
      return { file, path, key: (path.length > 1 ? path.slice(1) : path).join('/') };
    })
    .filter(({ path }) => {
      const name = path.at(-1);
      return (
        !/^[.~]/.test(name) &&
        name.toLowerCase() !== 'contact-sheet.jpg' &&
        !path.slice(1, -1).some((folder) => folder.startsWith('.') || folder === '__MACOSX')
      );
    })
    .sort((a, b) => naturalOrder.compare(a.key, b.key))
    .map(({ file }) => file);
  const isScan = (file) => /\.(jpe?g|tiff?)$/i.test(file.name);
  return { files: visible.filter(isScan), others: visible.filter((file) => !isScan(file)).map((file) => file.name) };
}

// Decodes one TIFF in its own worker, which is always terminated: when it answers, fails,
// takes too long or the selection is abandoned. Returns the thumbnail, oriented.
function tiffImage(file, signal) {
  return new Promise((resolve, reject) => {
    const worker = new Worker(TIFF_WORKER);
    const finish = (settle, value) => {
      clearTimeout(timer);
      signal?.removeEventListener('abort', abort);
      worker.terminate();
      settle(value);
    };
    const abort = () => finish(reject, new DOMException('The selection was replaced.', 'AbortError'));
    const timer = setTimeout(() => finish(reject, Error('Reading the scan took too long.')), TIFF_TIMEOUT);
    if (signal?.aborted) return abort();
    signal?.addEventListener('abort', abort);
    worker.onmessage = ({ data }) => (data.error ? finish(reject, Error(data.error)) : finish(resolve, data));
    worker.onerror = (event) => {
      event.preventDefault();
      finish(reject, Error('The file could not be read as a TIFF.'));
    };
    worker.postMessage({ file, width: SHEET.width, height: SHEET.height });
  }).then(async (data) => ({ ...data, image: oriented(await createImageBitmap(data.png), data.orientation) }));
}

// The thumbnail turned upright as TIFF orientation 1–8 says, the same steps as EXIF.
function oriented(bitmap, orientation) {
  const turned = orientation >= 5,
    canvas = document.createElement('canvas');
  canvas.width = turned ? bitmap.height : bitmap.width;
  canvas.height = turned ? bitmap.width : bitmap.height;
  const w = bitmap.width,
    h = bitmap.height;
  const matrix = { 2: [-1, 0, 0, 1, w, 0], 3: [-1, 0, 0, -1, w, h], 4: [1, 0, 0, -1, 0, h], 5: [0, 1, 1, 0, 0, 0],
    6: [0, 1, -1, 0, h, 0], 7: [0, -1, -1, 0, h, w], 8: [0, -1, 1, 0, 0, w] }[orientation];
  const context = canvas.getContext('2d');
  if (matrix) context.setTransform(...matrix);
  context.drawImage(bitmap, 0, 0);
  bitmap.close();
  return canvas;
}

// Whether this browser converts colours by the ICC profile of a PNG: a grey of 128 in a
// linear profile comes out near 188 when it does. Checked once, in the page's decoder.
let colourCheck;
function convertsColours() {
  colourCheck ||= new Promise((resolve, reject) => {
    const worker = new Worker(TIFF_WORKER);
    worker.onmessage = ({ data }) => (worker.terminate(), resolve(data.png));
    worker.onerror = (event) => (event.preventDefault(), worker.terminate(), reject(Error('no worker')));
    worker.postMessage({ probe: true });
  })
    .then(createImageBitmap)
    .then((bitmap) => {
      const context = Object.assign(document.createElement('canvas'), { width: 1, height: 1 }).getContext('2d');
      context.drawImage(bitmap, 0, 0);
      return context.getImageData(0, 0, 1, 1).data[0] > 160;
    })
    .catch(() => false);
  return colourCheck;
}

// One scan at a time, so a long roll of large scans does not fill the memory. Unreadable
// files are skipped with the reason; colours that could not be converted are noted.
async function sheetThumbs(files, progress, signal) {
  const thumbs = [],
    skipped = [],
    unconverted = [];
  for (const [index, file] of files.entries()) {
    if (signal?.aborted) throw new DOMException('The selection was replaced.', 'AbortError');
    progress(index, files.length);
    try {
      let bitmap;
      if (isTiff(file)) {
        const tiff = await tiffImage(file, signal);
        bitmap = tiff.image;
        if (tiff.profileIssue || (tiff.profile && !(await convertsColours()))) unconverted.push(file.name);
      } else bitmap = await createImageBitmap(file); // applies the EXIF orientation
      const scale = Math.min(1, SHEET.width / bitmap.width, SHEET.height / bitmap.height);
      const canvas = document.createElement('canvas');
      canvas.width = Math.max(1, Math.round(bitmap.width * scale));
      canvas.height = Math.max(1, Math.round(bitmap.height * scale));
      const context = canvas.getContext('2d');
      context.imageSmoothingQuality = 'high';
      context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
      bitmap.close?.();
      thumbs.push({ name: file.name, canvas });
    } catch (error) {
      if (error.name === 'AbortError') throw error;
      skipped.push(isTiff(file) ? `${file.name} (${error.message.replace(/\.$/, '')})` : file.name);
    }
  }
  return { thumbs, skipped, unconverted };
}

const sheetTitle = (loadedAt, film, camera) => [loadedAt, film, camera].filter(Boolean).join('   /   ');

function drawSheet(thumbs, title) {
  const { columns, width, height, gap } = SHEET;
  const top = gap + (title ? 66 : 0),
    stride = height + 36 + gap;
  const canvas = document.createElement('canvas');
  canvas.width = columns * (width + gap) + gap;
  canvas.height = top + Math.ceil(thumbs.length / columns) * stride;
  const context = canvas.getContext('2d');
  context.fillStyle = '#191919';
  context.fillRect(0, 0, canvas.width, canvas.height);
  context.textBaseline = 'top';
  if (title) {
    context.fillStyle = '#eeeeee';
    context.font = `36px ${SHEET.font}`;
    context.fillText(title, gap, gap);
  }
  context.font = `21px ${SHEET.font}`;
  context.textAlign = 'center';
  context.fillStyle = '#cccccc';
  thumbs.forEach(({ name, canvas: photo }, index) => {
    const x = gap + (index % columns) * (width + gap),
      y = top + Math.floor(index / columns) * stride;
    context.drawImage(photo, x + Math.floor((width - photo.width) / 2), y + Math.floor((height - photo.height) / 2));
    let label = name.split(/\r?\n/).join(' ');
    while (label.length > 4 && context.measureText(label).width > width) label = label.slice(0, -4) + '...';
    context.fillText(label, x + width / 2, y + height + 8);
  });
  return canvas;
}

// Base64 JPEG for the API, refused here when the server would refuse it.
async function sheetData(canvas) {
  const blob = await new Promise((resolve) => canvas.toBlob(resolve, 'image/jpeg', 0.93));
  if (!blob) throw Error('Unable to make the contact sheet in this browser.');
  if (blob.size > SHEET_MAX_BYTES) {
    track('sheet_prepared', { outcome: 'too_large' }); // in api.js
    const text = 'The contact sheet is larger than 15 MB. Split the roll into smaller folders.';
    throw Object.assign(Error(text), { reason: 'too_large' });
  }
  const url = await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(blob);
  });
  return url.slice(url.indexOf(',') + 1);
}
