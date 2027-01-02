// Runs the browser TIFF decoder (src/roll/web/static/tiff.js) in Node for tests/unit/test_tiff_decoder.py.
// Usage: node decode_tiff.mjs FILE...   prints one JSON line per file
//        node decode_tiff.mjs --profile  prints the linear test profile as base64
import { openAsBlob } from 'node:fs';
import { createRequire } from 'node:module';

const { tiffThumbnail, thumbnailPng, linearProfile, TiffError } = createRequire(import.meta.url)('../../src/roll/web/static/tiff.js');
const LIMIT_MS = 20000; // a damaged file must fail, never hang
const base64 = (bytes) => Buffer.from(bytes).toString('base64');

if (process.argv[2] === '--profile') {
  console.log(base64(linearProfile()));
  process.exit(0);
}
for (const path of process.argv.slice(2)) {
  const started = performance.now();
  let result;
  try {
    const file = await openAsBlob(path);
    let timer;
    const thumb = await Promise.race([
      tiffThumbnail(file, 480, 320),
      new Promise((_, reject) => (timer = setTimeout(() => reject(new Error('timeout')), LIMIT_MS))),
    ]).finally(() => clearTimeout(timer));
    const { pixels, profile, ...rest } = thumb;
    result = { ...rest, pixels: base64(pixels), profile: profile && base64(profile), png: base64(await thumbnailPng(thumb)) };
  } catch (error) {
    result = { error: error.message, kind: error instanceof TiffError ? 'TiffError' : error.constructor.name };
  }
  console.log(JSON.stringify({ path, ms: Math.round(performance.now() - started), ...result }));
}
