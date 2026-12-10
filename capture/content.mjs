import { createHash } from 'node:crypto';
import { lstat, readFile, readdir } from 'node:fs/promises';
import { join } from 'node:path';

export const mime = {
  '.html': 'text/html; charset=utf-8', '.css': 'text/css', '.js': 'text/javascript',
  '.mjs': 'text/javascript', '.json': 'application/json', '.svg': 'image/svg+xml',
  '.png': 'image/png', '.gif': 'image/gif', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
  '.webp': 'image/webp', '.avif': 'image/avif', '.ico': 'image/x-icon',
  '.woff': 'font/woff', '.woff2': 'font/woff2', '.ttf': 'font/ttf', '.otf': 'font/otf',
  '.wav': 'audio/wav', '.ogg': 'audio/ogg', '.mp3': 'audio/mpeg',
  '.mp4': 'video/mp4', '.webm': 'video/webm', '.wasm': 'application/wasm',
};

export async function readContent(root, entry = 'index.html') {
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
  if (!files.has('/' + entry)) throw new Error('The content directory must contain ' + entry + '.');
  return { files, sourceDigest: hash.digest('hex') };
}

export function wholeNumber(input, name, min, max) {
  const value = Number(input);
  if (!Number.isInteger(value) || value < min || value > max) {
    throw new Error(name + ' must be a whole number between ' + min + ' and ' + max + '.');
  }
  return value;
}
