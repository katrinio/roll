// Contact sheets drawn in the browser for rl serve, with the layout of sheets.render in
// Python: 6 columns of 480×320 cells, 14 px gaps, a title, file names, background #191919.
// Scans are read only here; the server receives the finished JPEG.
const SHEET = { columns: 6, width: 480, height: 320, gap: 14, font: '"DejaVu Sans", Arial, sans-serif' };
const SHEET_MAX_BYTES = 15 * 2 ** 20; // the server limit
const naturalOrder = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' });

// The same choice of files as sheets.sources: JPEG only for now, no hidden files or folders.
function sheetScans(fileList) {
  return [...fileList]
    .map((file) => {
      const path = (file.webkitRelativePath || file.name).split('/');
      return { file, path, key: (path.length > 1 ? path.slice(1) : path).join('/') };
    })
    .filter(({ path }) => {
      const name = path.at(-1);
      return (
        /\.jpe?g$/i.test(name) &&
        !/^[.~]/.test(name) &&
        name.toLowerCase() !== 'contact-sheet.jpg' &&
        !path.slice(1, -1).some((folder) => folder.startsWith('.') || folder === '__MACOSX')
      );
    })
    .sort((a, b) => naturalOrder.compare(a.key, b.key))
    .map(({ file }) => file);
}

// One scan at a time, so a long roll of large scans does not fill the memory.
async function sheetThumbs(files, progress) {
  const thumbs = [],
    skipped = [];
  for (const [index, file] of files.entries()) {
    progress(index, files.length);
    try {
      const bitmap = await createImageBitmap(file); // applies the EXIF orientation
      const scale = Math.min(1, SHEET.width / bitmap.width, SHEET.height / bitmap.height);
      const canvas = document.createElement('canvas');
      canvas.width = Math.max(1, Math.round(bitmap.width * scale));
      canvas.height = Math.max(1, Math.round(bitmap.height * scale));
      const context = canvas.getContext('2d');
      context.imageSmoothingQuality = 'high';
      context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
      bitmap.close();
      thumbs.push({ name: file.name, canvas });
    } catch {
      skipped.push(file.name);
    }
  }
  return { thumbs, skipped };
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
  if (blob.size > SHEET_MAX_BYTES) throw Error('The contact sheet is larger than 15 MB. Split the roll into smaller folders.');
  const url = await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(blob);
  });
  return url.slice(url.indexOf(',') + 1);
}
