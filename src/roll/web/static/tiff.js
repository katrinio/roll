// TIFF scans for contact sheets drawn in the browser (rl serve). Runs as a Web Worker that
// sheet.js starts for one file and terminates afterwards; tests load it in Node.
//
// It reads only what film scanners and photo editors write: one image, 8 or 16 bits,
// grey or RGB with an optional alpha channel, strips or tiles, no compression, LZW,
// Deflate or PackBits, horizontal predictor. Everything else is refused by name.
// The file is read in pieces and scaled down on the way: no full-size image is kept.
'use strict';

const TIFF_LIMITS = {
  pixels: 500e6, // larger scans are refused before any pixel is read
  chunk: 64 * 2 ** 20, // the most bytes one decoded strip or tile, or one read, may take
  entries: 4096, // IFD entries
  side: 1e6, // pixels on either side
  table: 16 * 2 ** 20, // bytes of one tag's values, such as strip offsets
  profile: 4 * 2 ** 20, // ICC profile
};
const BACKGROUND = 0x19; // the sheet background, #191919, under transparent pixels

class TiffError extends Error {} // its message is shown to the user as is

const TYPE_SIZES = { 1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4 };
const UNSUPPORTED_COMPRESSION = {
  2: 'CCITT', 3: 'CCITT fax', 4: 'CCITT fax', 6: 'JPEG', 7: 'JPEG', 99: 'JPEG', 34712: 'JPEG 2000',
  34892: 'JPEG', 34925: 'LZMA', 50000: 'Zstandard', 50001: 'WebP', 34887: 'LERC',
};
const UNSUPPORTED_PHOTOMETRIC = {
  3: 'palette colours', 4: 'a transparency mask', 5: 'CMYK', 6: 'YCbCr', 8: 'CIE Lab', 9: 'CIE Lab',
  10: 'CIE Lab', 32844: 'LogL', 32845: 'LogLuv', 32803: 'raw sensor data', 34892: 'raw sensor data',
};

const damaged = (why) => new TiffError(`The TIFF file is damaged: ${why}.`);
const unsupported = (what) => new TiffError(`${what} is not supported in TIFF files.`);

// Bytes [start, start + length) of the file, refused if they lie outside it.
async function readBytes(file, start, length) {
  if (!Number.isSafeInteger(start) || !Number.isSafeInteger(length) || start < 0 || length < 0 || start + length > file.size)
    throw damaged('data lies outside the file');
  return new Uint8Array(await file.slice(start, start + length).arrayBuffer());
}

// The first image directory: its entries, and readers for the values of each tag.
async function readDirectory(file) {
  if (file.size < 8) throw new TiffError('This is not a TIFF file.');
  const head = await readBytes(file, 0, 8);
  const order = String.fromCharCode(head[0], head[1]);
  if (order !== 'II' && order !== 'MM') throw new TiffError('This is not a TIFF file.');
  const little = order === 'II';
  const view = (bytes) => new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const magic = view(head).getUint16(2, little);
  if (magic === 43) throw unsupported('BigTIFF');
  if (magic !== 42) throw new TiffError('This is not a TIFF file.');
  const offset = view(head).getUint32(4, little);
  const count = view(await readBytes(file, offset, 2)).getUint16(0, little);
  if (count === 0 || count > TIFF_LIMITS.entries) throw damaged('the image directory is invalid');
  const table = await readBytes(file, offset + 2, count * 12);
  const entries = new Map();
  for (let i = 0; i < count; i++) {
    const at = i * 12,
      dv = view(table);
    const tag = dv.getUint16(at, little),
      type = dv.getUint16(at + 2, little),
      n = dv.getUint32(at + 4, little);
    if (!TYPE_SIZES[type] || entries.has(tag)) continue; // unknown types are skipped, as the standard says
    const size = n * TYPE_SIZES[type];
    entries.set(tag, { type, n, size, inline: size <= 4 ? table.subarray(at + 8, at + 8 + size) : null, at: dv.getUint32(at + 8, little) });
  }

  async function raw(tag, limit) {
    const entry = entries.get(tag);
    if (!entry) return null;
    if (entry.size > limit) throw damaged(`tag ${tag} is too large`);
    return entry.inline || readBytes(file, entry.at, entry.size);
  }
  // Unsigned integer values of a tag: BYTE, SHORT or LONG.
  async function numbers(tag, fallback, limit = TIFF_LIMITS.table) {
    const entry = entries.get(tag);
    if (!entry) return fallback;
    const size = TYPE_SIZES[entry.type];
    if (![1, 3, 4].includes(entry.type)) throw damaged(`tag ${tag} has the wrong type`);
    const bytes = view(await raw(tag, limit));
    return Uint32Array.from({ length: entry.n }, (_, i) =>
      size === 1 ? bytes.getUint8(i) : size === 2 ? bytes.getUint16(i * 2, little) : bytes.getUint32(i * 4, little),
    );
  }
  async function number(tag, fallback) {
    const values = await numbers(tag, null, 64);
    if (values === null) return fallback;
    if (!values.length) throw damaged(`tag ${tag} is empty`);
    return values[0];
  }
  return { little, entries, raw, numbers, number };
}

// What the decoder needs to know about the image, checked before any pixel is read.
async function readLayout(file) {
  const dir = await readDirectory(file);
  const width = await dir.number(256),
    height = await dir.number(257);
  if (!width || !height) throw damaged('the image size is missing');
  if (width > TIFF_LIMITS.side || height > TIFF_LIMITS.side)
    throw new TiffError('Scans wider or taller than 1,000,000 pixels are not supported.');
  if (width * height > TIFF_LIMITS.pixels)
    throw new TiffError(`The scan has ${Math.round((width * height) / 1e6)} megapixels; the limit is ${TIFF_LIMITS.pixels / 1e6}.`);
  const samples = await dir.number(277, 1);
  if (!samples || samples > 16) throw damaged('the number of samples is invalid');
  const bits = await dir.numbers(258, [1], 64);
  if (!bits.length || bits.some((b) => b !== bits[0])) throw unsupported('Mixed bit depths');
  if (bits[0] !== 8 && bits[0] !== 16) throw unsupported(`${bits[0]}-bit samples`);
  const formats = await dir.numbers(339, [1], 64);
  if (formats.some((f) => f !== 1)) throw unsupported('Floating-point or signed samples');
  const photometric = await dir.number(262, samples >= 3 ? 2 : 1);
  if (UNSUPPORTED_PHOTOMETRIC[photometric]) throw unsupported(UNSUPPORTED_PHOTOMETRIC[photometric]);
  if (![0, 1, 2].includes(photometric)) throw unsupported(`Colour model ${photometric}`);
  const colors = photometric === 2 ? 3 : 1;
  if (samples < colors) throw damaged('it has fewer samples than colours');
  if (samples > 1 && (await dir.number(284, 1)) === 2) throw unsupported('Separate colour planes');
  const compression = await dir.number(259, 1);
  if (UNSUPPORTED_COMPRESSION[compression]) throw unsupported(`${UNSUPPORTED_COMPRESSION[compression]} compression`);
  if (![1, 5, 8, 32946, 32773].includes(compression)) throw unsupported(`Compression ${compression}`);
  const predictor = await dir.number(317, 1);
  if (predictor === 3) throw unsupported('The floating-point predictor');
  if (predictor !== 1 && predictor !== 2) throw unsupported(`Predictor ${predictor}`);
  const extra = await dir.numbers(338, [], 64);
  const alpha = samples > colors && (extra[0] === 1 || extra[0] === 2) ? { associated: extra[0] === 1 } : null;
  const tagged = await dir.number(274, 1),
    orientation = tagged >= 1 && tagged <= 8 ? tagged : 1;
  const bytes = bits[0] / 8,
    pixelBytes = samples * bytes;

  let chunks;
  if (dir.entries.has(322)) {
    const tileWidth = await dir.number(322),
      tileHeight = await dir.number(323);
    if (!tileWidth || !tileHeight) throw damaged('the tile size is invalid');
    const across = Math.ceil(width / tileWidth),
      down = Math.ceil(height / tileHeight);
    const offsets = await dir.numbers(324, null),
      counts = await dir.numbers(325, null);
    if (!offsets || !counts || offsets.length < across * down || counts.length < across * down)
      throw damaged('tiles are missing');
    if (tileWidth * tileHeight * pixelBytes > TIFF_LIMITS.chunk)
      throw new TiffError('Tiles larger than 64 MiB are not supported in TIFF files.');
    // Tiles may reach far past the image, so its own pixels do not limit the work.
    if (across * down * tileWidth * tileHeight > 2 * TIFF_LIMITS.pixels)
      throw new TiffError('Tiles much larger than the image are not supported in TIFF files.');
    chunks = function* () {
      for (let i = 0; i < across * down; i++)
        yield { offset: offsets[i], count: counts[i], x: (i % across) * tileWidth, y: Math.floor(i / across) * tileHeight, rows: tileHeight, stride: tileWidth };
    };
  } else {
    const rowsPerStrip = Math.min(await dir.number(278, height), height);
    if (!rowsPerStrip) throw damaged('rows per strip is zero');
    const strips = Math.ceil(height / rowsPerStrip);
    const offsets = await dir.numbers(273, null);
    let counts = await dir.numbers(279, null);
    if (!counts && compression === 1 && strips === 1) counts = [width * height * pixelBytes];
    if (!offsets || !counts || offsets.length < strips || counts.length < strips) throw damaged('strips are missing');
    if (compression !== 1 && rowsPerStrip * width * pixelBytes > TIFF_LIMITS.chunk)
      throw new TiffError('Compressed strips larger than 64 MiB are not supported in TIFF files.');
    chunks = function* () {
      for (let i = 0, y = 0; i < strips; i++, y += rowsPerStrip)
        yield { offset: offsets[i], count: counts[i], x: 0, y, rows: Math.min(rowsPerStrip, height - y), stride: width };
    };
  }
  return { dir, width, height, samples, colors, bytes, pixelBytes, compression, predictor, alpha, orientation, chunks };
}

// TIFF LZW: MSB-first codes of 9 to 12 bits. Writes at most out.length bytes.
function lzw(input, out) {
  if (input.length > 1 && input[0] === 0 && input[1] & 1) throw unsupported('Old-style LZW');
  const prefix = new Int32Array(4096),
    suffix = new Uint8Array(4096),
    length = new Uint32Array(4096),
    first = new Uint8Array(4096);
  for (let i = 0; i < 256; i++) (prefix[i] = -1), (suffix[i] = first[i] = i), (length[i] = 1);
  let next = 258,
    width = 9,
    previous = -1,
    pos = 0,
    bits = 0,
    buffer = 0,
    at = 0;
  const write = (code) => {
    const n = length[code];
    let end = pos + n;
    // Codes longer than the room left are cut at the end of the buffer.
    for (let c = code, i = n - 1; i >= 0; i--, c = prefix[c]) if (pos + i < out.length) out[pos + i] = suffix[c];
    pos = Math.min(end, out.length);
  };
  while (pos < out.length) {
    while (bits < width && at < input.length) (buffer = ((buffer << 8) | input[at++]) >>> 0), (bits += 8);
    if (bits < width) break;
    const code = (buffer >>> (bits - width)) & ((1 << width) - 1);
    bits -= width;
    buffer &= (1 << bits) - 1;
    if (code === 257) break;
    if (code === 256) {
      (next = 258), (width = 9), (previous = -1);
      continue;
    }
    if (previous === -1) {
      if (code > 255) throw damaged('LZW data is invalid');
      write(code);
    } else if (code < next) {
      write(code);
      if (next < 4096) add(previous, first[code]);
    } else if (code === next && next < 4096) {
      add(previous, first[previous]);
      write(code);
    } else throw damaged('LZW data is invalid');
    previous = code;
    // Early change: the code width grows one code before the table fills.
    if (next + 1 >= 1 << width && width < 12) width++;
  }
  return pos;
  function add(code, char) {
    prefix[next] = code;
    suffix[next] = char;
    first[next] = first[code];
    length[next] = length[code] + 1;
    next++;
  }
}

function packBits(input, out) {
  let pos = 0,
    at = 0;
  while (at < input.length && pos < out.length) {
    const n = (input[at++] << 24) >> 24;
    if (n >= 0) {
      const end = Math.min(at + n + 1, input.length);
      for (; at < end && pos < out.length; ) out[pos++] = input[at++];
      at = end;
    } else if (n !== -128) {
      if (at >= input.length) break;
      const value = input[at++];
      for (let i = 0; i < 1 - n && pos < out.length; i++) out[pos++] = value;
    }
  }
  return pos;
}

// zlib data, inflated by the browser; reading stops once out is full.
async function inflate(input, out) {
  const reader = new Blob([input]).stream().pipeThrough(new DecompressionStream('deflate')).getReader();
  let pos = 0;
  try {
    while (pos < out.length) {
      const { done, value } = await reader.read();
      if (done) break;
      const n = Math.min(value.length, out.length - pos);
      out.set(value.subarray(0, n), pos);
      pos += n;
    }
  } catch (error) {
    if (pos < out.length) throw damaged('Deflate data is invalid');
  } finally {
    reader.cancel().catch(() => {});
  }
  return pos;
}

// Undo the horizontal predictor, row by row, in the file's byte order.
function unpredict(data, rows, stride, layout) {
  const { samples, bytes, dir } = layout,
    rowBytes = stride * samples * bytes;
  if (bytes === 1) {
    for (let r = 0; r < rows; r++)
      for (let i = r * rowBytes + samples, end = (r + 1) * rowBytes; i < end; i++) data[i] = (data[i] + data[i - samples]) & 255;
    return;
  }
  const view = new DataView(data.buffer, data.byteOffset, data.byteLength),
    little = dir.little,
    step = samples * 2;
  for (let r = 0; r < rows; r++)
    for (let i = r * rowBytes + step, end = (r + 1) * rowBytes; i < end; i += 2)
      view.setUint16(i, (view.getUint16(i, little) + view.getUint16(i - step, little)) & 65535, little);
}

// Scales the image into a thumbnail that fits maxWidth × maxHeight once oriented, never
// enlarging it. Each thumbnail pixel is the average of the scan pixels it covers.
async function tiffThumbnail(file, maxWidth, maxHeight) {
  const layout = await readLayout(file);
  const { width, height, samples, colors, bytes, pixelBytes, alpha, orientation, compression, dir } = layout;
  const turned = orientation >= 5 && orientation <= 8;
  const scale = Math.min(1, maxWidth / (turned ? height : width), maxHeight / (turned ? width : height));
  const tw = Math.max(1, Math.round(width * scale)),
    th = Math.max(1, Math.round(height * scale));
  const sums = new Float64Array(tw * th * 4),
    counts = new Float64Array(tw * th);
  const xs = new Uint32Array(width);
  for (let x = 0; x < width; x++) xs[x] = Math.floor((x * tw) / width);
  const max = bytes === 1 ? 255 : 65535,
    invert = colors === 1 && (await dir.number(262, 1)) === 0;
  const little = dir.little;

  // Adds rows of chunk data (stride pixels wide) that start at image row y and column x.
  function add(data, x, y, rows, stride) {
    const view = new DataView(data.buffer, data.byteOffset, data.byteLength);
    const sample = bytes === 1 ? (i) => data[i] : (i) => view.getUint16(i, little);
    const visible = Math.min(stride, width - x);
    for (let r = 0; r < rows && y + r < height; r++) {
      const row = Math.floor(((y + r) * th) / height) * tw;
      let i = r * stride * pixelBytes;
      for (let c = 0; c < visible; c++, i += pixelBytes) {
        const cell = row + xs[x + c],
          s = cell * 4;
        const a = alpha ? sample(i + colors * bytes) : max;
        const weight = alpha && !alpha.associated ? a / max : 1; // keep colour sums premultiplied
        if (colors === 1) {
          const v = invert ? max - sample(i) : sample(i);
          sums[s] += v * weight;
        } else {
          sums[s] += sample(i) * weight;
          sums[s + 1] += sample(i + bytes) * weight;
          sums[s + 2] += sample(i + 2 * bytes) * weight;
        }
        sums[s + 3] += a;
        counts[cell]++;
      }
    }
  }

  for (const chunk of layout.chunks()) {
    const rowBytes = chunk.stride * pixelBytes;
    if (compression === 1 && layout.predictor === 1) {
      // Uncompressed data is read straight from the file, a band of rows at a time.
      const band = Math.max(1, Math.floor(TIFF_LIMITS.chunk / rowBytes));
      if (rowBytes > TIFF_LIMITS.chunk) throw new TiffError('Rows larger than 64 MiB are not supported in TIFF files.');
      const available = Math.min(chunk.rows, Math.floor(chunk.count / rowBytes));
      if (available < chunk.rows) throw damaged('a strip or tile is shorter than its image rows');
      for (let r = 0; r < chunk.rows; r += band) {
        const rows = Math.min(band, chunk.rows - r);
        add(await readBytes(file, chunk.offset + r * rowBytes, rows * rowBytes), chunk.x, chunk.y + r, rows, chunk.stride);
      }
      continue;
    }
    const expected = chunk.rows * rowBytes;
    if (expected > TIFF_LIMITS.chunk) throw new TiffError('Strips larger than 64 MiB are not supported in TIFF files.');
    if (chunk.count > TIFF_LIMITS.chunk + 65536) throw damaged('a strip or tile is too large');
    // None of the compressions makes data more than twice as long, whatever the file says.
    const input = await readBytes(file, chunk.offset, Math.min(chunk.count, 2 * expected + 1024));
    const out = new Uint8Array(expected);
    const written =
      compression === 1 ? (out.set(input.subarray(0, expected)), Math.min(input.length, expected))
      : compression === 5 ? lzw(input, out)
      : compression === 32773 ? packBits(input, out)
      : await inflate(input, out);
    if (written < expected) throw damaged('a strip or tile is shorter than its image rows');
    if (layout.predictor === 2) unpredict(out, chunk.rows, chunk.stride, layout);
    add(out, chunk.x, chunk.y, chunk.rows, chunk.stride);
  }

  const channels = colors === 1 ? 1 : 3,
    pixels = new Uint8Array(tw * th * channels);
  for (let cell = 0; cell < tw * th; cell++) {
    const n = counts[cell] || 1,
      s = cell * 4,
      covered = sums[s + 3] / n / max;
    for (let c = 0; c < channels; c++) {
      const value = (sums[s + c] / n / max) * 255 + BACKGROUND * (1 - covered);
      pixels[cell * channels + c] = Math.max(0, Math.min(255, Math.round(value)));
    }
  }
  return { width: tw, height: th, channels, pixels, orientation, ...(await readProfile(dir, colors)) };
}

// The embedded ICC profile, if it is one the browser can apply to these pixels.
async function readProfile(dir, colors) {
  const entry = dir.entries.get(34675);
  if (!entry) return { profile: null, profileIssue: null };
  try {
    const bytes = await dir.raw(34675, TIFF_LIMITS.profile);
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    const text = (at) => String.fromCharCode(...bytes.subarray(at, at + 4));
    const size = bytes.length >= 132 ? view.getUint32(0) : 0;
    if (size < 132 || size > bytes.length || text(36) !== 'acsp') return { profile: null, profileIssue: 'unreadable' };
    if (text(16) !== (colors === 3 ? 'RGB ' : 'GRAY')) return { profile: null, profileIssue: 'mismatched' };
    return { profile: bytes.slice(0, size), profileIssue: null };
  } catch (error) {
    if (!(error instanceof TiffError)) throw error;
    return { profile: null, profileIssue: 'unreadable' };
  }
}

// PNG of the thumbnail, with its ICC profile so the browser converts the colours.
async function thumbnailPng({ width, height, channels, pixels, profile }) {
  const zlib = async (data) => new Uint8Array(await new Response(new Blob([data]).stream().pipeThrough(new CompressionStream('deflate'))).arrayBuffer());
  const rows = new Uint8Array(height * (width * channels + 1));
  for (let y = 0; y < height; y++) rows.set(pixels.subarray(y * width * channels, (y + 1) * width * channels), y * (width * channels + 1) + 1);
  const header = new Uint8Array(13);
  new DataView(header.buffer).setUint32(0, width);
  new DataView(header.buffer).setUint32(4, height);
  header.set([8, channels === 3 ? 2 : 0, 0, 0, 0], 8);
  const parts = [new Uint8Array([137, 80, 78, 71, 13, 10, 26, 10]), pngChunk('IHDR', header)];
  if (profile) parts.push(pngChunk('iCCP', concat([new TextEncoder().encode('ICC profile'), new Uint8Array([0, 0]), await zlib(profile)])));
  parts.push(pngChunk('IDAT', await zlib(rows)), pngChunk('IEND', new Uint8Array(0)));
  return concat(parts);
}

const CRC_TABLE = Uint32Array.from({ length: 256 }, (_, n) => {
  for (let k = 0; k < 8; k++) n = n & 1 ? 0xedb88320 ^ (n >>> 1) : n >>> 1;
  return n >>> 0;
});
function pngChunk(type, data) {
  const chunk = new Uint8Array(12 + data.length),
    view = new DataView(chunk.buffer);
  view.setUint32(0, data.length);
  chunk.set(new TextEncoder().encode(type), 4);
  chunk.set(data, 8);
  let crc = 0xffffffff;
  for (let i = 4; i < 8 + data.length; i++) crc = CRC_TABLE[(crc ^ chunk[i]) & 255] ^ (crc >>> 8);
  view.setUint32(8 + data.length, (crc ^ 0xffffffff) >>> 0);
  return chunk;
}
function concat(parts) {
  const out = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
  let at = 0;
  for (const part of parts) out.set(part, at), (at += part.length);
  return out;
}

// A gamma 1.0 RGB profile with sRGB primaries, for checking that the browser applies
// profiles at all: a mid grey of 128 in it is about 188 in sRGB.
function linearProfile() {
  const s15 = (v) => Math.round(v * 65536);
  const xyz = (x, y, z) => [...[0x58595a20, 0], s15(x), s15(y), s15(z)];
  const tags = [
    ['desc', [0x64657363, 0, 7, 0x6c696e65, 0x61720000, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0]],
    ['wtpt', xyz(0.9642, 1, 0.8249)],
    ['rXYZ', xyz(0.4361, 0.2225, 0.0139)],
    ['gXYZ', xyz(0.3851, 0.7169, 0.0971)],
    ['bXYZ', xyz(0.1431, 0.0606, 0.7141)],
    ['rTRC', [0x63757276, 0, 1, 0x01000000]],
    ['cprt', [0x74657874, 0, 0x50440000]],
  ];
  const all = [...tags, ['gTRC', null], ['bTRC', null]];
  const words = [];
  const placed = new Map();
  let at = 128 + 4 + all.length * 12;
  for (const [name, body] of tags) placed.set(name, [at, body.length * 4]), (at += body.length * 4), words.push(...body);
  placed.set('gTRC', placed.get('rTRC'));
  placed.set('bTRC', placed.get('rTRC'));
  const out = new DataView(new ArrayBuffer(at));
  const ascii = (offset, s) => [...s].forEach((ch, i) => out.setUint8(offset + i, ch.charCodeAt(0)));
  out.setUint32(0, at);
  out.setUint32(8, 0x02100000);
  ascii(12, 'mntrRGB XYZ ');
  ascii(36, 'acsp');
  [0.9642, 1, 0.8249].forEach((v, i) => out.setInt32(68 + i * 4, s15(v)));
  out.setUint32(128, all.length);
  all.forEach(([name], i) => {
    ascii(132 + i * 12, name);
    out.setUint32(136 + i * 12, placed.get(name)[0]);
    out.setUint32(140 + i * 12, placed.get(name)[1]);
  });
  words.forEach((w, i) => out.setUint32(128 + 4 + all.length * 12 + i * 4, w >>> 0));
  return new Uint8Array(out.buffer);
}

const TIFF_MESSAGES = {
  memory: 'There is not enough memory to read this scan.',
  unreadable: 'The file could not be read as a TIFF.',
};

if (typeof WorkerGlobalScope !== 'undefined' && self instanceof WorkerGlobalScope) {
  self.onmessage = async ({ data: { file, width, height, probe } }) => {
    try {
      if (probe) {
        // One grey pixel in a linear profile: sheet.js checks whether the browser converts it.
        const pixels = new Uint8Array([128, 128, 128]);
        self.postMessage({ png: new Blob([await thumbnailPng({ width: 1, height: 1, channels: 3, pixels, profile: linearProfile() })], { type: 'image/png' }) });
        return;
      }
      const thumb = await tiffThumbnail(file, width, height);
      const png = new Blob([await thumbnailPng(thumb)], { type: 'image/png' });
      self.postMessage({ png, orientation: thumb.orientation, profile: !!thumb.profile, profileIssue: thumb.profileIssue });
    } catch (error) {
      const message = error instanceof TiffError ? error.message : error instanceof RangeError ? TIFF_MESSAGES.memory : TIFF_MESSAGES.unreadable;
      self.postMessage({ error: message });
    }
  };
}
if (typeof module !== 'undefined') module.exports = { tiffThumbnail, thumbnailPng, linearProfile, TiffError, TIFF_LIMITS };
