#!/usr/bin/env node
import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { once } from 'node:events';
import { lstat, mkdir, mkdtemp, readFile, readdir, rename, rm, stat, writeFile } from 'node:fs/promises';
import { dirname, extname, isAbsolute, join, relative, resolve, sep } from 'node:path';
import { pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';
import { chromium } from 'playwright';

const uploadLimit = 16_000_000;
const site = 'http://frame-review.invalid';
const mime = {
  '.html': 'text/html; charset=utf-8', '.css': 'text/css', '.js': 'text/javascript',
  '.mjs': 'text/javascript', '.json': 'application/json', '.svg': 'image/svg+xml',
  '.png': 'image/png', '.gif': 'image/gif', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
  '.webp': 'image/webp', '.avif': 'image/avif', '.ico': 'image/x-icon',
  '.woff': 'font/woff', '.woff2': 'font/woff2', '.ttf': 'font/ttf', '.otf': 'font/otf',
  '.wav': 'audio/wav', '.ogg': 'audio/ogg', '.mp3': 'audio/mpeg',
  '.mp4': 'video/mp4', '.webm': 'video/webm', '.wasm': 'application/wasm',
};

async function readContent(root) {
  const files = new Map();
  const hash = createHash('sha256');
  async function visit(folder, prefix) {
    for (const name of (await readdir(folder)).sort()) {
      if (name.startsWith('.')) continue;
      const path = join(folder, name);
      const entry = await lstat(path);
      const relative = prefix + name;
      if (entry.isDirectory()) {
        await visit(path, relative + '/');
      } else if (entry.isFile()) {
        const bytes = await readFile(path);
        files.set('/' + relative, bytes);
        hash.update(relative).update('\0').update(createHash('sha256').update(bytes).digest());
      } else {
        throw new Error('Stage ordinary files in the content directory. Unsupported entry: ' + relative);
      }
    }
  }
  await visit(root, '');
  if (!files.has('/index.html')) throw new Error('The content directory must contain index.html.');
  return { files, sourceDigest: hash.digest('hex') };
}

function wholeNumber(input, name, min, max) {
  const value = Number(input);
  if (!Number.isInteger(value) || value < min || value > max) {
    throw new Error(name + ' must be a whole number between ' + min + ' and ' + max + '.');
  }
  return value;
}

async function record({ content, walkthrough, out, width, height, fps }) {
  const contentRoot = resolve(content);
  const output = resolve(out);
  const outputLocation = relative(contentRoot, output);
  if (!isAbsolute(outputLocation) && outputLocation !== '..' && !outputLocation.startsWith('..' + sep)) {
    throw new Error('Put the capture output alongside the content directory so it is outside the publish bundle.');
  }
  const { files, sourceDigest } = await readContent(contentRoot);
  const { default: run } = await import(pathToFileURL(resolve(walkthrough)).href);
  if (typeof run !== 'function') throw new Error('The walkthrough must export a default async function.');
  try {
    await lstat(output);
    throw new Error('Choose a new output directory for this capture.');
  } catch (error) {
    if (error.code !== 'ENOENT') throw error;
  }
  await mkdir(dirname(output), { recursive: true });
  const temporary = await mkdtemp(join(dirname(output), '.capture-'));
  let browser;
  let encoder;
  let encoded;
  try {
    browser = await chromium.launch();
    const page = await browser.newPage({
      viewport: { width, height }, deviceScaleFactor: 1, hasTouch: true, serviceWorkers: 'block',
    });
    page.setDefaultTimeout(5_000);
    let pageError;
    page.on('pageerror', error => { pageError ??= error; });
    await page.route(site + '/**', async route => {
      const path = decodeURIComponent(new URL(route.request().url()).pathname);
      const filename = path.endsWith('/') ? path + 'index.html' : path;
      const bytes = files.get(filename);
      if (!bytes) {
        await route.fulfill({ status: 404, body: 'Missing draft file' });
        return;
      }
      await route.fulfill({ body: bytes, contentType: mime[extname(filename).toLowerCase()] || 'application/octet-stream' });
    });
    await page.clock.install();
    await page.goto(site);
    await page.evaluate(() => document.fonts.ready.then(() => undefined));
    await page.clock.pauseAt(new Date(await page.evaluate(() => Date.now()) + 300));

    const videoPath = join(temporary, 'capture.mp4');
    encoder = spawn('ffmpeg', ['-hide_banner', '-loglevel', 'error', '-f', 'image2pipe', '-framerate', String(fps),
      '-vcodec', 'mjpeg', '-i', 'pipe:0', '-an', '-vf', 'pad=ceil(iw/2)*2:ceil(ih/2)*2:0:0',
      '-c:v', 'libx264', '-preset', 'fast', '-crf', '19', '-pix_fmt', 'yuv420p', '-g', String(Math.max(1, Math.round(fps / 4))),
      '-bf', '0', '-movflags', '+faststart', videoPath], { stdio: ['pipe', 'ignore', 'inherit'] });
    encoder.stdin.on('error', () => {});
    encoded = once(encoder, 'close').then(([code]) => {
      if (code !== 0) throw new Error('FFmpeg could not encode the walkthrough.');
    }).catch(error => {
      if (error.code === 'ENOENT') throw new Error('Install FFmpeg with libx264 and add it to PATH.');
      throw error;
    });
    encoded.catch(() => {});

    const chapters = [];
    let frames = 0;
    let inChapter = false;
    async function sample() {
      if (!inChapter) throw new Error('Record frames inside a chapter.');
      if (pageError) throw pageError;
      const time = Math.round(frames * 1000 / fps);
      const prior = Math.round((frames - 1) * 1000 / fps);
      if (frames) await page.clock.runFor(time - prior);
      const image = await page.screenshot({ type: 'jpeg', quality: 90, timeout: 5_000 });
      const chapter = chapters.at(-1);
      if (chapter.frame === frames) chapter.image = 'data:image/jpeg;base64,' + image.toString('base64');
      try {
        await new Promise((done, fail) => encoder.stdin.write(image, error => error ? fail(error) : done()));
      } catch (error) {
        await encoded;
        throw error;
      }
      frames++;
    }

    async function hold(seconds) {
      if (!Number.isFinite(seconds) || seconds <= 0) throw new Error('Pass a positive number of seconds to hold.');
      const end = frames + Math.max(1, Math.round(seconds * fps));
      while (frames < end) await sample();
    }

    async function until(check, description, seconds = 5) {
      if (!Number.isFinite(seconds) || seconds <= 0) throw new Error('Pass a positive timeout to until.');
      const end = frames + Math.ceil(seconds * fps);
      while (!await check()) {
        if (frames === end) throw new Error('Timed out waiting for ' + description + '.');
        await sample();
      }
    }

    async function drag(target, from, to, seconds = .35) {
      const bounds = await target.boundingBox();
      if (!bounds || ![...from, ...to].every(value => Number.isFinite(value) && value >= 0 && value <= 1)
          || from.length !== 2 || to.length !== 2 || !Number.isFinite(seconds) || seconds <= 0) {
        throw new Error('Drag needs a visible target, two fractional coordinates, and a positive duration.');
      }
      const move = ([x, y]) => page.mouse.move(bounds.x + x * bounds.width, bounds.y + y * bounds.height);
      await move(from);
      await page.mouse.down();
      try {
        const steps = Math.max(2, Math.round(seconds * fps));
        for (let step = 1; step <= steps; step++) {
          await move(from.map((value, axis) => value + (to[axis] - value) * step / steps));
          await sample();
        }
      } finally {
        await page.mouse.up();
      }
    }

    async function chapter(title, action) {
      if (inChapter || typeof title !== 'string' || title.length < 1 || title.length > 120 || chapters.length === 120) {
        throw new Error('Use up to 120 named, non-nested chapters.');
      }
      const start = frames;
      chapters.push({ frame: start, title });
      inChapter = true;
      process.stderr.write('Recording ' + title + '\n');
      try {
        await action();
        if (frames === start) throw new Error('Capture at least one frame using hold, drag, or until.');
      } catch (error) {
        throw new Error(title + ': ' + error.message, { cause: error });
      } finally {
        inChapter = false;
      }
    }

    await run({ page, chapter, hold, until, drag });
    if (!frames || !chapters.length) throw new Error('The walkthrough needs at least one chapter.');
    if (pageError) throw pageError;
    encoder.stdin.end();
    await encoded;
    const manifest = { sourcePath: 'index.html', sourceDigest, width, height, fps, duration: frames, chapters };
    const manifestJson = JSON.stringify(manifest, null, 2) + '\n';
    const videoSize = (await stat(videoPath)).size;
    if (4 * Math.ceil(videoSize / 3) + Buffer.byteLength(manifestJson) + 256 > uploadLimit) {
      throw new Error('The capture exceeds the 16 MB upload limit. Use a shorter walkthrough, lower capture rate, or a smaller viewport.');
    }
    await writeFile(join(temporary, 'manifest.json'), manifestJson);
    await rename(temporary, output);
    console.log(JSON.stringify({ directory: output, frames, fps, chapters: chapters.length, sourceDigest }));
  } finally {
    if (encoder && encoder.exitCode === null && encoder.signalCode === null) {
      // A failed walkthrough can leave FFmpeg blocked on the image pipe.
      encoder.stdin.destroy();
      encoder.kill('SIGKILL');
      await encoded.catch(() => {});
    }
    await browser?.close();
    await rm(temporary, { recursive: true, force: true });
  }
}

async function main() {
  const { values } = parseArgs({ options: {
    content: { type: 'string' }, walkthrough: { type: 'string' }, out: { type: 'string' },
    width: { type: 'string', default: '390' }, height: { type: 'string', default: '693' },
    fps: { type: 'string', default: '30' }, help: { type: 'boolean', short: 'h' },
  } });
  if (values.help) {
    console.log('Usage: node record.mjs --content DIR --walkthrough FILE.mjs --out NEW_DIR [--width 390 --height 693 --fps 30]');
    return;
  }
  if (!values.content || !values.walkthrough || !values.out) {
    throw new Error('Set --content, --walkthrough, and --out. Use --help for usage.');
  }
  const width = wholeNumber(values.width, 'Width', 1, 3_840);
  const height = wholeNumber(values.height, 'Height', 1, 3_840);
  const fps = wholeNumber(values.fps, 'Capture rate', 1, 60);
  if (width / height < .25 || width / height > 4) throw new Error('The viewport ratio must be between 1:4 and 4:1.');
  await record({ ...values, width, height, fps });
}

main().catch(error => {
  console.error(error.message);
  process.exitCode = 1;
});
