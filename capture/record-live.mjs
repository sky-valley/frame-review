#!/usr/bin/env node
import { createHash } from 'node:crypto';
import { mkdir, readFile, realpath, writeFile } from 'node:fs/promises';
import { dirname, extname, isAbsolute, relative, resolve, sep } from 'node:path';
import { pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';
import { chromium } from 'playwright';
import { mime, readContent, wholeNumber } from './content.mjs';

const site = 'http://frame-review.invalid';
const prefix = '/live/';
const runtimeName = '_frame_review_v1.js';
const runtime = new URL('../frame_review/static/' + runtimeName, import.meta.url);

function digestBundle(files) {
  const hash = createHash('sha256');
  for (const path of [...files.keys()].sort()) {
    hash.update(path.slice(1)).update('\0').update(createHash('sha256').update(files.get(path)).digest());
  }
  return hash.digest('hex');
}

async function record(options) {
  const content = await realpath(options.content);
  const out = resolve(options.out);
  const walk = await realpath(options.walkthrough);
  for (const path of [out, walk]) {
    const location = relative(content, path);
    if (!isAbsolute(location) && location !== '..' && !location.startsWith('..' + sep)) {
      throw new Error('Keep the live walkthrough and its companion outside the publish bundle.');
    }
  }
  // Resolve the existing ancestor as well, so writing through a directory symlink cannot edit the bundle.
  let ancestor = dirname(out);
  let realAncestor;
  while (!realAncestor) {
    try {
      realAncestor = await realpath(ancestor);
    } catch (error) {
      if (error.code !== 'ENOENT' || ancestor === dirname(ancestor)) throw error;
      ancestor = dirname(ancestor);
    }
  }
  const realOutput = resolve(realAncestor, relative(ancestor, out));
  const inside = relative(content, realOutput);
  if (!isAbsolute(inside) && inside !== '..' && !inside.startsWith('..' + sep)) {
    throw new Error('Write the companion outside the publish bundle.');
  }
  const entry = options.entry;
  if (!/^[\w.-][\w./ -]*\.html?$/i.test(entry)) throw new Error('Set --entry to an HTML file in the content directory.');
  const { files } = await readContent(content, entry);
  if (files.has('/' + runtimeName)) throw new Error('The bundle uses a reserved Frame Review filename.');
  const sourceDigest = digestBundle(files);
  const { default: run, probes } = await import(pathToFileURL(walk).href);
  if (typeof run !== 'function' || !Array.isArray(probes) || probes.length < 1 || probes.length > 40
      || probes.some(probe => !probe?.selector || !['text', 'count', 'visible'].includes(probe.read))) {
    throw new Error('The walkthrough needs a default async function and 1 to 40 exported state probes.');
  }

  const { width, height, fps } = options;
  const browser = await chromium.launch();
  let companion;
  try {
    const page = await browser.newPage({ viewport: { width, height }, deviceScaleFactor: 1, serviceWorkers: 'block' });
    page.setDefaultTimeout(5_000);
    const entryUrl = prefix + entry.split('/').map(encodeURIComponent).join('/');
    const bridge = await readFile(runtime);
    const allowed = site + prefix;
    const policy = `sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline' ${allowed}; style-src 'unsafe-inline' ${allowed}; img-src ${allowed} data: blob:; font-src ${allowed} data:; media-src ${allowed} data: blob:; connect-src ${allowed}; base-uri 'none'; form-action 'none'; frame-ancestors 'self'`;
    await page.route(site + '/**', async route => {
      const path = decodeURIComponent(new URL(route.request().url()).pathname);
      if (path === '/') {
        return route.fulfill({ contentType: 'text/html', body:
          `<!doctype html><iframe sandbox="allow-scripts" src="${entryUrl}" style="border:0;position:absolute;inset:0;width:100%;height:100%"></iframe>` });
      }
      if (!path.startsWith(prefix)) return route.fulfill({ status: 404 });
      const name = path.slice(prefix.length - 1);
      const bytes = name === '/' + runtimeName ? bridge : files.get(name);
      if (!bytes) return route.fulfill({ status: 404 });
      let body = bytes;
      if (name === '/' + entry) {
        const html = new TextDecoder('utf-8', { fatal: true }).decode(bytes);
        const preamble = html.match(/^(?:\s*<!doctype[^>]*>)?(?:\s*(?:<html\b[^>]*>\s*)?<head\b[^>]*>)?/i)[0];
        body = html.slice(0, preamble.length) + '<script src="' + prefix + runtimeName + '"></script>' + html.slice(preamble.length);
      }
      return route.fulfill({ body, contentType: mime[extname(name).toLowerCase()] || (name.endsWith('.htm') ? 'text/html' : 'application/octet-stream'),
        headers: { 'Access-Control-Allow-Origin': 'null', 'Content-Security-Policy': policy } });
    });
    await page.goto(site);
    const frame = page.frames()[1];
    await frame.evaluate(async () => { await document.fonts.ready; });
    const chapters = [];
    const events = [];
    const checkpoints = [];
    let duration = 0;
    let activeChapter;
    let lastState;

    async function sample(actions = []) {
      if (!activeChapter || duration === 7200) throw new Error('Record inside a chapter and keep the walkthrough under 7,200 frames.');
      if (actions.length) events.push([duration, actions]);
      const state = await frame.evaluate(args => window.frameReviewLive.step(args), { frame: duration, actions, probes, fps });
      if (state !== lastState) {
        if (state.length > 32_000) throw new Error('A state checkpoint exceeds 32,000 characters.');
        checkpoints.push([duration, state]);
        lastState = state;
      }
      if (activeChapter.frame === duration) {
        const thumbnail = await page.screenshot({ type: 'jpeg', quality: 72, timeout: 5_000 });
        activeChapter.image = 'data:image/jpeg;base64,' + thumbnail.toString('base64');
      }
      duration++;
    }

    function frameCount(seconds) {
      if (!Number.isFinite(seconds) || seconds <= 0) throw new Error('Use a positive number of seconds.');
      return Math.max(1, Math.round(fps * seconds));
    }

    async function hold(seconds) {
      const count = frameCount(seconds);
      for (let index = 0; index < count; index++) await sample();
    }

    async function until(check, description, timeout = 5) {
      const end = duration + frameCount(timeout);
      while (!await check()) {
        if (duration === end) throw new Error('Timed out waiting for ' + description + '.');
        await sample();
      }
    }

    async function gesture(selector, points, seconds = .35) {
      if (!Array.isArray(points) || points.length < 2 || points.some(point =>
        point.length !== 2 || point.some(value => !Number.isFinite(value) || value < 0 || value > 1))) {
        throw new Error('A gesture needs two or more fractional points inside its target.');
      }
      const bounds = await frame.evaluate(selector => window.frameReviewLive.bounds(selector), selector);
      const steps = Math.max(points.length - 1, frameCount(seconds));
      for (let step = 0; step <= steps; step++) {
        const index = step / steps * (points.length - 1);
        const from = points[Math.floor(index)];
        const to = points[Math.ceil(index)];
        const [x, y] = from.map((value, axis) => value + (to[axis] - value) * (index % 1));
        const clientX = bounds.x + x * bounds.width;
        const clientY = bounds.y + y * bounds.height;
        if (clientX < 0 || clientX >= width || clientY < 0 || clientY >= height) {
          throw new Error('A gesture point is outside the review viewport.');
        }
        const type = step === 0 ? 'pointerdown' : step === steps ? 'pointerup' : 'pointermove';
        await sample([{ type, selector, x: clientX, y: clientY }]);
      }
    }

    async function chapter(title, action) {
      if (activeChapter || typeof title !== 'string' || !title.length || title.length > 120 || chapters.length === 120) {
        throw new Error('Use up to 120 named, non-nested chapters.');
      }
      activeChapter = { frame: duration, title };
      chapters.push(activeChapter);
      console.error('Recording ' + title);
      try {
        await action();
        if (duration === activeChapter.frame) throw new Error('Record at least one frame.');
      } catch (error) {
        throw new Error(title + ': ' + error.message, { cause: error });
      } finally {
        activeChapter = null;
      }
    }

    await run({ frame, chapter, hold, until, gesture,
      click: selector => sample([{ type: 'click', selector }]),
      drag: (selector, from, to, seconds) => gesture(selector, [from, to], seconds),
      keyDown: key => sample([{ type: 'keydown', key }]),
      keyUp: key => sample([{ type: 'keyup', key }]),
    });
    if (!duration) throw new Error('The walkthrough did not record any frames.');
    companion = { schema: 1, sourcePath: entry, sourceDigest, width, height, fps, duration, chapters, probes, events, checkpoints };
  } finally {
    await browser.close();
  }
  await mkdir(dirname(realOutput), { recursive: true });
  await writeFile(realOutput, JSON.stringify(companion) + '\n', { flag: 'wx' });
  console.log(JSON.stringify({ companion: realOutput, frames: companion.duration, fps, sourceDigest }));
}

async function main() {
  const { values } = parseArgs({ options: {
    content: { type: 'string' }, walkthrough: { type: 'string' }, out: { type: 'string' },
    entry: { type: 'string', default: 'index.html' }, width: { type: 'string', default: '390' },
    height: { type: 'string', default: '693' }, fps: { type: 'string', default: '30' },
    help: { type: 'boolean', short: 'h' },
  } });
  if (values.help) {
    console.log('Usage: node capture/record-live.mjs --content DIR --walkthrough FILE.mjs --out NEW_COMPANION.json [--entry index.html --width 390 --height 693 --fps 30]');
    return;
  }
  if (!values.content || !values.walkthrough || !values.out) throw new Error('Set --content, --walkthrough, and --out.');
  const width = wholeNumber(values.width, 'Width', 1, 3840);
  const height = wholeNumber(values.height, 'Height', 1, 3840);
  const fps = wholeNumber(values.fps, 'Frame rate', 1, 60);
  if (width / height < .25 || width / height > 4) throw new Error('The viewport ratio must be between 1:4 and 4:1.');
  await record({ ...values, width, height, fps });
}

main().catch(error => {
  console.error(error.message);
  process.exitCode = 1;
});
