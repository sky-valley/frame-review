'use strict';

const find = id => document.getElementById(id);
const project = JSON.parse(find('project-data').textContent);
const { fps, duration, chapters } = project;
const storageKey = 'frame-review:' + project.id;
const versionUrl = '/api/versions/' + encodeURIComponent(project.id);
const projectUrl = '/api/bits/' + encodeURIComponent(project.projectId);
const notesUrl = versionUrl + '/notes';
const versionPicker = find('version-picker');
const localStatus = find('local-status');
const signIn = find('review-sign-in');
signIn.hidden = !project.signInRequired;
const saveNote = find('save-note');
const clamp = (value, min, max) => Math.min(max, Math.max(min, value));
const percent = frame => frame / duration * 100;
const track = find('tracks');
const scrub = find('seek-control');
let preview = find('preview-frame');
const live = project.live ? { frame: -1, requested: null, connected: false, status: 'loading' } : null;
const capture = project.capture ? find('capture-frame') : null;
const lastFrame = capture || live ? duration - 1 : duration;
const player = find('play');
const pinButton = find('pin-button');
const placement = find('placement');
const composer = find('composer');
const copy = find('note-text');
const restingHint = matchMedia('(pointer: coarse)').matches
  ? 'Drag the playhead to scrub'
  : 'Space to play · ← → to step';
const liveDialog = find('live-dialog');
const liveFrame = find('live-frame');
const copyNotesButton = find('copy-notes');
const notesExport = find('notes-export');
let original;

let currentFrame = clamp(project.start, 0, lastFrame);
// A draft that gives its design size in pixels is drawn at that size and scaled to fit,
// so fixed-size text keeps its proportions. Small numbers such as 9 by 16 only set the shape.
const designed = Boolean(live) || project.width >= 100 && project.height >= 100;
function fitFrame(frame, box) {
  if (!designed || !box.clientWidth || !box.clientHeight) return;
  const scale = Math.min(box.clientWidth / project.width, box.clientHeight / project.height);
  frame.style.width = project.width + 'px';
  frame.style.height = project.height + 'px';
  frame.style.transformOrigin = '0 0';
  frame.style.transform = 'translate(' + (box.clientWidth - project.width * scale) / 2 + 'px, '
    + (box.clientHeight - project.height * scale) / 2 + 'px) scale(' + scale + ')';
}
if (project.width > 0 && project.height > 0) {
  const divisor = (a, b) => b ? divisor(b, a % b) : a;
  const shared = divisor(project.width, project.height);
  find('stage').style.setProperty('--shape', project.width / project.height);
  find('format-label').textContent = designed ? project.width + '×' + project.height
    : project.width / shared + ':' + project.height / shared;
  if (!capture) {
    new ResizeObserver(() => fitFrame(preview, find('stage'))).observe(find('stage'));
    new ResizeObserver(() => fitFrame(liveFrame, liveFrame.parentElement)).observe(liveFrame.parentElement);
  }
}
let ready = false;
let playing = false;
let request = null;
let clockFrame = 0;
let clockStart = 0;
let speed = 1;
let drag = null;
let selected = null;
let placing = false;
let rubber = null;
let draft = null;
let deleted = null;
let activeChapter = null;
let renderedPins = '';
let sentFrame = -1;
let copyFeedbackTimer;
let notesReady = false;
let savingNote = false;
const noteRows = new Map();
const noteMarkers = new Map();

function validNote(note) {
  return note && typeof note.id === 'string' && Number.isInteger(note.number) && note.number > 0
    && Number.isInteger(note.frame) && note.frame >= 0 && note.frame <= duration
    && Number.isFinite(note.x) && note.x >= 0 && note.x <= 1
    && Number.isFinite(note.y) && note.y >= 0 && note.y <= 1
    && (note.width == null ? note.height == null : note.width > 0 && note.height > 0)
    && typeof note.text === 'string' && Boolean(note.text.trim());
}

const saved = { notes: [] };

async function loadCatalog() {
  try {
    const response = await fetch(projectUrl);
    if (!response.ok) return;
    const { versions } = await response.json();
    const options = versions.map((version, index) => new Option(index ? version.revision : `${version.revision} · Latest`, version.reviewPath));
    versionPicker.replaceChildren(...options);
    versionPicker.value = project.reviewPath;
  } catch {
    // The loaded review stays available while the version catalog is offline.
  }
}

versionPicker.addEventListener('change', () => {
  location.assign(versionPicker.selectedIndex === 0 ? project.projectPath : versionPicker.value);
});

window.addEventListener('focus', async () => {
  loadCatalog();
  if (!notesReady || savingNote) return;
  try {
    const result = await noteRequest();
    if (!draft && !savingNote && JSON.stringify(saved.notes) !== JSON.stringify(result.notes)) {
      saved.notes = result.notes;
      paintNotes();
    }
  } catch {
    // Keep the last confirmed notes if the service is restarting.
  }
});

function legacyNotes() {
  try {
    const stored = JSON.parse(localStorage.getItem(storageKey));
    return Array.isArray(stored?.notes) ? stored.notes.filter(validNote) : [];
  } catch {
    return [];
  }
}

async function noteRequest(body) {
  const response = body ? await fetch(notesUrl, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
  }) : await fetch(notesUrl);
  const result = await response.json();
  if (response.status === 401) signIn.hidden = false;
  if (!response.ok) throw new Error(result.error || 'Could not contact storage.');
  signIn.hidden = !result.signInRequired;
  return result;
}

function updateNoteStorage(label, detail = '') {
  localStatus.textContent = label;
  localStatus.title = detail;
}

async function initializeNotes() {
  try {
    const previous = legacyNotes();
    const result = await noteRequest(previous.length && !project.signInRequired ? { operation: 'import', notes: previous } : undefined);
    saved.notes = result.notes;
    notesReady = true;
    updateNoteStorage('Saved to disk');
    paintNotes();
  } catch (error) {
    updateNoteStorage('Storage unavailable', error.message);
    announce('Could not open note storage. Reload the page to retry.');
  }
  updateTransport();
}

async function changeNotes(body) {
  if (!notesReady || savingNote) return null;
  savingNote = true;
  saveNote.disabled = true;
  find('cancel-note').disabled = true;
  find('undo-delete').disabled = true;
  updateNoteStorage('Saving…');
  try {
    const result = await noteRequest(body);
    saved.notes = result.notes;
    updateNoteStorage('Saved to disk');
    return result;
  } catch (error) {
    updateNoteStorage('Storage error', error.message);
    const errorText = find('note-error');
    errorText.textContent = error.message;
    errorText.hidden = !draft;
    announce(error.message);
    return null;
  } finally {
    savingNote = false;
    saveNote.disabled = false;
    find('cancel-note').disabled = false;
    find('undo-delete').disabled = false;
  }
}

function announce(message) {
  find('announcement').textContent = message;
}

function timecode(frame) {
  const pad = number => String(number).padStart(2, '0');
  return [Math.floor(frame / (60 * fps)), Math.floor(frame / fps) % 60, frame % fps].map(pad).join(':');
}

function shotAt(frame) {
  let shot = chapters[0];
  for (const chapter of chapters) {
    if (chapter.frame > frame) break;
    shot = chapter;
  }
  return shot;
}

function shortTime(seconds) {
  return Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2, '0');
}

function drawTimeline() {
  const ruler = find('ruler');
  for (let seconds = 0; seconds <= Math.floor(duration / fps); seconds++) {
    const tick = document.createElement('div');
    const major = seconds % 5 === 0;
    tick.className = major ? 'tick major' : 'tick';
    tick.style.left = percent(seconds * fps) + '%';
    if (major && (duration / fps - seconds > 1.7)) {
      const label = document.createElement('span');
      label.textContent = shortTime(seconds);
      tick.append(label);
    }
    ruler.append(tick);
  }

  const strip = find('filmstrip');
  chapters.forEach((chapter, index) => {
    const end = chapters[index + 1]?.frame ?? duration;
    const scene = document.createElement('div');
    scene.className = 'scene';
    scene.style.left = percent(chapter.frame) + '%';
    scene.style.width = percent(end - chapter.frame) + '%';
    if (chapter.image) scene.style.backgroundImage = 'url("' + chapter.image + '")';
    scene.style.backgroundPosition = chapter.crop || 'center';
    const label = document.createElement('span');
    label.textContent = chapter.title;
    scene.append(label);
    strip.append(scene);
    chapter.node = scene;
  });
  scrub.setAttribute('aria-valuemin', '0');
  scrub.setAttribute('aria-valuemax', String(lastFrame));
  find('duration').textContent = timecode(duration);
}

function paintFrame() {
  const shot = shotAt(currentFrame);
  if (shot !== activeChapter) {
    activeChapter?.node.classList.remove('active');
    shot.node.classList.add('active');
    activeChapter = shot;
    find('current-shot').textContent = shot.title;
  }
  const time = timecode(currentFrame);
  find('current-time').textContent = time;
  scrub.setAttribute('aria-valuenow', String(currentFrame));
  scrub.setAttribute('aria-valuetext', time + ', ' + shot.title);
  find('playhead').style.left = percent(currentFrame) + '%';
  if (ready && sentFrame !== currentFrame && (!capture || !playing)) {
    sentFrame = currentFrame;
    if (capture) {
      // Seek inside the sample so rounding at a frame boundary can't select its neighbor.
      capture.currentTime = (currentFrame + .5) / fps;
      updateTransport();
    } else if (live) {
      restoreLiveFrame();
    } else {
      preview.contentWindow.postMessage({ type: 'frame-review:seek', frame: currentFrame }, '*');
    }
  }
  paintPins();
}

function highlight(id) {
  if (id === selected) return;
  noteRows.get(selected)?.classList.remove('selected');
  noteMarkers.get(selected)?.classList.remove('selected');
  selected = id;
  noteRows.get(selected)?.classList.add('selected');
  noteMarkers.get(selected)?.classList.add('selected');
}

function seek(frame, preserveSelection = false) {
  currentFrame = clamp(Math.round(frame), 0, lastFrame);
  if (!preserveSelection) {
    const note = saved.notes.find(note => note.id === selected);
    if (note && note.frame !== currentFrame) highlight(null);
  }
  paintFrame();
}

function updateTransport() {
  player.setAttribute('aria-label', playing ? 'Pause' : 'Play');
  player.title = playing ? 'Pause (Space)' : 'Play (Space)';
  find('play-glyph').setAttribute('href', playing ? '#i-pause' : '#i-play');
  player.classList.toggle('running', playing);
  player.disabled = !ready;
  find('open-live').disabled = !ready || Boolean(capture);
  pinButton.disabled = !ready || !notesReady || Boolean(capture?.seeking) || liveUnavailable();
  if (live) updateLiveControls();
  find('start').disabled = !ready;
  find('prev').disabled = !ready;
  find('next').disabled = !ready;
  scrub.setAttribute('aria-disabled', String(!ready));
}

function pause() {
  const wasPlaying = playing;
  playing = false;
  if (request !== null) cancelAnimationFrame(request);
  request = null;
  if (capture && wasPlaying) {
    capture.pause();
    sentFrame = -1;
    seek(capturePosition());
  }
  updateTransport();
}

function capturePosition() {
  return Math.min(lastFrame, Math.floor(capture.currentTime * fps));
}

function tick(now) {
  if (!playing) return;
  seek(capture ? capturePosition() : clockFrame + (now - clockStart) * fps * speed / 1000);
  if (capture ? capture.ended : currentFrame === lastFrame) pause();
  else request = requestAnimationFrame(tick);
}

function togglePlay() {
  if (!ready) return;
  if (playing) {
    pause();
    return;
  }
  stopPlacing();
  if (currentFrame === lastFrame) seek(0);
  if (live) restoreLiveFrame();
  clockFrame = currentFrame;
  clockStart = performance.now();
  playing = true;
  if (capture) {
    capture.playbackRate = speed;
    capture.play().catch(error => {
      if (error.name !== 'AbortError') showPreviewError();
    });
  }
  updateTransport();
  request = requestAnimationFrame(tick);
}

function moveTo(frame) {
  if (!ready) return;
  pause();
  stopPlacing();
  seek(frame);
  if (live) restoreLiveFrame();
}

function scrubAt(clientX) {
  const rect = track.getBoundingClientRect();
  seek((clientX - rect.left) / rect.width * duration);
  if (live) restoreLiveFrame();
}

scrub.addEventListener('pointerdown', event => {
  if (!ready || drag !== null || !event.isPrimary || event.button !== 0) return;
  pause();
  stopPlacing();
  drag = event.pointerId;
  scrub.setPointerCapture(event.pointerId);
  scrub.classList.add('dragging');
  scrub.focus({ preventScroll: true });
  scrubAt(event.clientX);
});
scrub.addEventListener('pointermove', event => {
  if (event.pointerId === drag) scrubAt(event.clientX);
});
function endScrub(event) {
  if (event.pointerId !== drag) return;
  if (event.type === 'pointerup') scrubAt(event.clientX);
  drag = null;
  scrub.classList.remove('dragging');
}
for (const name of ['pointerup', 'pointercancel', 'lostpointercapture']) scrub.addEventListener(name, endScrub);

player.addEventListener('click', togglePlay);
find('start').addEventListener('click', () => moveTo(0));
find('prev').addEventListener('click', () => moveTo(currentFrame - 1));
find('next').addEventListener('click', () => moveTo(currentFrame + 1));
find('speed').addEventListener('change', event => {
  clockStart = performance.now();
  clockFrame = currentFrame;
  speed = Number(event.target.value);
  if (capture) capture.playbackRate = speed;
});
document.addEventListener('visibilitychange', () => {
  if (document.hidden && playing) pause();
});

function notesInOrder() {
  return [...saved.notes].sort((a, b) => a.frame - b.frame || a.number - b.number);
}

function formatNotesForAgent(notes) {
  const title = document.querySelector('.project h1').textContent;
  const position = value => (value * 100).toFixed(1) + '%';
  const heading = [
    'Frame Review notes for ' + title + ' (' + project.revision + ')',
    'Source: ' + project.sourcePath,
    'Timecodes are MM:SS:FF at ' + fps + ' fps. Pin coordinates are percentages from the top-left of the canvas. A boxed note marks the area that starts at its pin.',
  ].join('\n');
  const entries = notes.map(note => {
    const anchor = 'Note ' + note.number + ' — ' + shotAt(note.frame).title + ' at ' + timecode(note.frame)
      + ' (frame ' + note.frame + ', x ' + position(note.x) + ', y ' + position(note.y)
      + (hasBox(note) ? ', box ' + position(note.width) + ' wide by ' + position(note.height) + ' tall' : '') + ')';
    return anchor + '\n' + note.text.split('\n').map(line => '> ' + line).join('\n');
  });
  return [heading, ...entries].join('\n\n');
}

copyNotesButton.addEventListener('click', async () => {
  const notes = notesInOrder();
  if (!notes.length) return;
  const text = formatNotesForAgent(notes);
  try {
    await navigator.clipboard.writeText(text);
    announce('Copied ' + notes.length + (notes.length === 1 ? ' note.' : ' notes.'));
    copyNotesButton.textContent = 'Copied';
    clearTimeout(copyFeedbackTimer);
    copyFeedbackTimer = setTimeout(() => { copyNotesButton.textContent = 'Copy for agent'; }, 1800);
  } catch {
    const copyField = find('notes-export-text');
    copyField.value = text;
    notesExport.showModal();
    copyField.focus();
    copyField.select();
  }
});
find('close-notes-export').addEventListener('click', () => notesExport.close());

function paintNotes() {
  const list = find('note-list');
  const markerTrack = find('note-track');
  const rows = document.createDocumentFragment();
  const markers = document.createDocumentFragment();
  noteRows.clear();
  noteMarkers.clear();
  const laneAt = [-Infinity, -Infinity];
  const separation = 18 / Math.max(1, track.clientWidth) * duration;
  const ordered = notesInOrder();
  for (const note of ordered) {
    const row = find('note-row').content.firstElementChild.cloneNode(true);
    row.querySelector('.note-number').textContent = note.number;
    row.querySelector('time').textContent = timecode(note.frame);
    row.querySelector('.note-shot').textContent = shotAt(note.frame).title;
    row.querySelector('.note-copy').textContent = note.text;
    row.querySelector('.note-jump').addEventListener('click', () => jumpTo(note));
    const edit = row.querySelector('.edit-note');
    row.querySelector('.row-actions').hidden = note.canEdit === false;
    edit.setAttribute('aria-label', 'Edit note ' + note.number);
    edit.addEventListener('click', () => editNote(note));
    const remove = row.querySelector('.remove-note');
    remove.setAttribute('aria-label', 'Delete note ' + note.number);
    remove.addEventListener('click', () => deleteNote(note));
    row.classList.toggle('selected', note.id === selected);
    noteRows.set(note.id, row);
    rows.append(row);

    const marker = document.createElement('button');
    const lane = laneAt[0] + separation <= note.frame ? 0 : 1;
    laneAt[lane] = note.frame;
    marker.className = 'track-pin';
    marker.classList.toggle('selected', note.id === selected);
    marker.type = 'button';
    marker.textContent = note.number;
    marker.style.left = 'clamp(8px, ' + percent(note.frame) + '%, calc(100% - 8px))';
    marker.style.top = (1 + 15 * lane) + 'px';
    marker.title = timecode(note.frame) + ' · ' + note.text.slice(0, 120);
    marker.setAttribute('aria-label', 'Go to note ' + note.number + ' at ' + timecode(note.frame));
    marker.addEventListener('click', () => jumpTo(note, true));
    noteMarkers.set(note.id, marker);
    markers.append(marker);
  }
  list.replaceChildren(rows);
  markerTrack.replaceChildren(markers);
  find('note-count').textContent = saved.notes.length;
  copyNotesButton.disabled = saved.notes.length === 0;
  find('empty-notes').hidden = saved.notes.length > 0 || Boolean(draft);
  renderedPins = '';
  paintPins();
}

function hasBox(note) {
  return note.width > 0 && note.height > 0;
}

// The area between two canvas points, or a single point when the drag is too small to be deliberate.
function areaBetween(start, end) {
  const width = Math.abs(end.x - start.x);
  const height = Math.abs(end.y - start.y);
  if (width < .02 || height < .02) return { x: start.x, y: start.y, width: null, height: null };
  return { x: Math.min(start.x, end.x), y: Math.min(start.y, end.y), width, height };
}

function canvasPoint(event) {
  const bounds = find('stage-overlay').getBoundingClientRect();
  return { x: clamp((event.clientX - bounds.left) / bounds.width, 0, 1),
           y: clamp((event.clientY - bounds.top) / bounds.height, 0, 1) };
}

function boxNode(note, pending = false) {
  const box = document.createElement('span');
  box.className = 'canvas-box';
  box.classList.toggle('pending', pending);
  box.classList.toggle('selected', note.id === selected);
  box.style.left = note.x * 100 + '%';
  box.style.top = note.y * 100 + '%';
  box.style.width = note.width * 100 + '%';
  box.style.height = note.height * 100 + '%';
  box.setAttribute('aria-hidden', 'true');
  return box;
}

// Drag the new note's pin to box the area the note is about.
function resizeDraft(event) {
  if (!draft || draft.id || savingNote || event.button) return;
  event.preventDefault();
  // The pin sits on the box's top left corner, so dragging it moves that corner and the opposite one stays put.
  const anchor = hasBox(draft) ? { x: draft.x + draft.width, y: draft.y + draft.height } : { x: draft.x, y: draft.y };
  const move = moved => {
    Object.assign(draft, areaBetween(anchor, canvasPoint(moved)));
    paintPins();
  };
  const end = () => {
    removeEventListener('pointermove', move);
    removeEventListener('pointerup', end);
    removeEventListener('pointercancel', end);
    copy.focus({ preventScroll: true });
  };
  addEventListener('pointermove', move);
  addEventListener('pointerup', end);
  addEventListener('pointercancel', end);
}

function pinNode(note, pending = false) {
  const pin = document.createElement(pending ? 'span' : 'button');
  pin.className = 'canvas-pin';
  pin.classList.toggle('pending', pending);
  pin.classList.toggle('selected', note.id === selected);
  pin.style.left = note.x * 100 + '%';
  pin.style.top = note.y * 100 + '%';
  pin.textContent = pending ? '+' : note.number;
  if (pending) {
    pin.setAttribute('aria-hidden', 'true');
    pin.title = 'Drag to box an area';
    pin.addEventListener('pointerdown', resizeDraft);
  } else {
    pin.type = 'button';
    pin.style.zIndex = note.id === selected ? 2 : 1;
    pin.setAttribute('aria-label', 'Show note ' + note.number);
    pin.title = note.text.slice(0, 140);
    pin.addEventListener('click', () => jumpTo(note, true));
  }
  return pin;
}

function paintPins() {
  // Keep the pin visible for a few frames when the user lands close to it by dragging.
  const nearby = playing || placing || capture?.seeking || liveUnavailable() ? [] : saved.notes.filter(note => Math.abs(note.frame - currentFrame) <= 5);
  const pending = draft && !draft.id && Math.abs(draft.frame - currentFrame) <= 5;
  const area = note => [note.x, note.y, note.width, note.height].join(',');
  const key = nearby.map(note => note.id).join('/') + '|' + selected + '|' + (pending ? area(draft) : '')
    + '|' + (rubber ? area(rubber) : '');
  if (key === renderedPins) return;
  renderedPins = key;
  const boxes = nearby.filter(hasBox).map(note => boxNode(note));
  const pins = nearby.map(note => pinNode(note));
  if (pending) {
    if (hasBox(draft)) boxes.push(boxNode(draft, true));
    // Keep the pin being dragged in place so its pointer listeners survive the repaint.
    const current = find('canvas-pins').querySelector('.canvas-pin.pending');
    if (current) {
      current.style.left = draft.x * 100 + '%';
      current.style.top = draft.y * 100 + '%';
    }
    pins.push(current ?? pinNode(draft, true));
  }
  if (rubber && hasBox(rubber)) boxes.push(boxNode(rubber, true));
  find('canvas-pins').replaceChildren(...boxes, ...pins);
}

function jumpTo(note, focusNote = false) {
  pause();
  stopPlacing();
  highlight(note.id);
  seek(note.frame, true);
  if (live) restoreLiveFrame();
  const row = noteRows.get(note.id);
  if (focusNote) {
    row?.querySelector('.note-jump').focus({ preventScroll: true });
    row?.scrollIntoView({ block: 'nearest' });
  }
}

function stopPlacing(shouldPaint = true) {
  placing = false;
  rubber = null;
  placement.hidden = true;
  find('stage').classList.remove('placing');
  pinButton.setAttribute('aria-pressed', 'false');
  find('canvas-hint').textContent = restingHint;
  if (shouldPaint) paintPins();
}

function beginPin() {
  if (!ready || !notesReady || savingNote || capture?.seeking || liveUnavailable()) return;
  if (draft) {
    copy.focus();
    return;
  }
  if (placing) {
    stopPlacing();
    pinButton.focus();
    return;
  }
  pause();
  placing = true;
  placement.hidden = false;
  find('stage').classList.add('placing');
  pinButton.setAttribute('aria-pressed', 'true');
  find('canvas-hint').textContent = 'Click to place your pin, or drag to box an area';
  paintPins();
  placement.focus({ preventScroll: true });
  announce('Choose a spot on the artwork.');
}

function openComposer(note) {
  draft = note;
  versionPicker.disabled = true;
  composer.hidden = false;
  find('composer-title').textContent = draft.id ? 'Edit note' : 'New note';
  find('draft-pin').textContent = draft.id ? draft.number : '+';
  find('draft-time').textContent = timecode(draft.frame);
  saveNote.textContent = draft.id ? 'Save note' : 'Add note';
  find('note-error').hidden = true;
  copy.setCustomValidity('');
  copy.value = draft.text ?? '';
  find('empty-notes').hidden = true;
  paintPins();
  copy.focus({ preventScroll: true });
  composer.scrollIntoView({ block: 'nearest' });
}

function closeComposer() {
  draft = null;
  versionPicker.disabled = false;
  composer.hidden = true;
  copy.value = '';
  find('empty-notes').hidden = saved.notes.length > 0;
  paintPins();
}

function editNote(note) {
  if (savingNote) return;
  if (draft) {
    copy.focus();
    return;
  }
  jumpTo(note);
  openComposer(note);
}

async function deleteNote(note) {
  const result = await changeNotes({ operation: 'delete', id: note.id, revision: note.revision });
  if (!result) return;
  if (draft?.id === note.id) closeComposer();
  if (selected === note.id) highlight(null);
  deleted = result.note;
  paintNotes();
  find('undo-note').hidden = false;
  find('undo-delete').focus({ preventScroll: true });
  announce('Note ' + note.number + ' deleted. Undo is available.');
}

pinButton.addEventListener('click', beginPin);
let placementStart = null;
placement.addEventListener('pointerdown', event => {
  if (event.button || capture?.seeking || liveUnavailable()) return;
  placementStart = canvasPoint(event);
  rubber = null;
  placement.setPointerCapture(event.pointerId);
});
placement.addEventListener('pointermove', event => {
  if (!placementStart) return;
  rubber = areaBetween(placementStart, canvasPoint(event));
  paintPins();
});
placement.addEventListener('pointercancel', () => {
  placementStart = rubber = null;
  paintPins();
});
placement.addEventListener('click', event => {
  if (capture?.seeking || liveUnavailable()) return;
  const area = rubber ?? (event.detail ? canvasPoint(event) : { x: .5, y: .5 });
  placementStart = null;
  stopPlacing(false);
  openComposer({ frame: currentFrame, x: area.x, y: area.y, width: area.width ?? null, height: area.height ?? null });
});
copy.addEventListener('input', () => copy.setCustomValidity(''));
find('cancel-note').addEventListener('click', () => {
  closeComposer();
  pinButton.focus({ preventScroll: true });
});
composer.addEventListener('submit', async event => {
  event.preventDefault();
  if (!draft || savingNote) return;
  const text = copy.value.trim();
  if (!text) {
    copy.setCustomValidity('Write a note before saving.');
    copy.reportValidity();
    return;
  }
  const { id, frame, x, y, width, height, revision } = draft;
  find('note-error').hidden = true;
  let body;
  if (id) {
    body = { operation: 'edit', id, revision, text };
  } else {
    draft.submitId ??= globalThis.crypto?.randomUUID?.() ?? Date.now() + '/' + Math.random().toString(36).slice(2);
    body = { operation: 'create', note: { id: draft.submitId, frame, x, y, text, width: width ?? null, height: height ?? null } };
  }
  const result = await changeNotes(body);
  if (!result) return;
  closeComposer();
  paintNotes();
  jumpTo(result.note, true);
  announce('Note ' + result.note.number + ' saved at ' + timecode(result.note.frame) + '.');
});
find('undo-delete').addEventListener('click', async () => {
  if (!deleted) return;
  const result = await changeNotes({ operation: 'restore', id: deleted.id, revision: deleted.revision });
  if (!result) return;
  deleted = null;
  find('undo-note').hidden = true;
  paintNotes();
  jumpTo(result.note, true);
  announce('Note ' + result.note.number + ' restored.');
});

find('open-live').addEventListener('click', async () => {
  pause();
  stopPlacing();
  if (live) {
    restoreLiveFrame();
    return;
  }
  liveDialog.showModal();
  find('close-live').focus();
  try {
    original ??= await fetchAnimation('/animation');
    if (liveDialog.open) liveFrame.srcdoc = original;
  } catch {
    liveDialog.close();
    announce('Could not load the interactive preview. Try again.');
  }
});
find('close-live').addEventListener('click', () => liveDialog.close());
liveDialog.addEventListener('close', () => {
  liveFrame.removeAttribute('srcdoc');
  find('open-live').focus({ preventScroll: true });
});

document.addEventListener('keydown', event => {
  if (liveDialog.open || notesExport.open) return;
  if (event.key === 'Escape') {
    if (savingNote) return;
    if (draft) {
      closeComposer();
      pinButton.focus({ preventScroll: true });
    } else if (placing) {
      stopPlacing();
      pinButton.focus({ preventScroll: true });
    }
    return;
  }
  if (event.key === 'Enter' && (event.metaKey || event.ctrlKey) && draft) {
    event.preventDefault();
    composer.requestSubmit();
    return;
  }
  const target = event.target;
  if (target instanceof HTMLElement && target.closest('textarea, select, input, [contenteditable]')) return;
  if (event.metaKey || event.ctrlKey || event.altKey) return;
  if (event.key.toLowerCase() === 'n' && !event.repeat) {
    event.preventDefault();
    beginPin();
  } else if (event.code === 'Space' && !target.closest('button, a')) {
    event.preventDefault();
    if (!event.repeat) togglePlay();
  } else if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
    event.preventDefault();
    const sign = event.key === 'ArrowLeft' ? -1 : 1;
    moveTo(currentFrame + sign * (event.shiftKey ? fps : 1));
  } else if (event.key === 'Home' || event.key === 'End') {
    event.preventDefault();
    moveTo(event.key === 'Home' ? 0 : duration);
  }
});

drawTimeline();
find('canvas-hint').textContent = restingHint;
paintNotes();
paintFrame();
updateTransport();
initializeNotes();
loadCatalog();
new ResizeObserver(paintNotes).observe(track);

const bridge = '(' + function(frameRate, lastFrame) {
  const render = window.renderReviewFrame;
  if (typeof render !== 'function') return;
  addEventListener('message', event => {
    if (event.source !== parent || event.data?.type !== 'frame-review:seek' || !Number.isInteger(event.data.frame)) return;
    try {
      render(Math.min(lastFrame, Math.max(0, event.data.frame)) / frameRate);
      document.documentElement.dataset.frame = event.data.frame;
    } catch {
      parent.postMessage({ type: 'frame-review:error' }, '*');
    }
  });
  parent.postMessage({ type: 'frame-review:ready' }, '*');
} + ')(' + fps + ',' + (duration - 1) + ');';

function showPreviewError() {
  ready = false;
  pause();
  find('preview-error').hidden = false;
}

function previewReady() {
  ready = true;
  find('preview-error').hidden = true;
  updateTransport();
  paintFrame();
}

async function fetchAnimation(path) {
  const response = await fetch(versionUrl + path);
  if (!response.ok) throw new Error('Animation source could not be loaded.');
  return response.text();
}

function liveUnavailable() {
  return live && (live.status !== 'restored' || live.frame !== currentFrame);
}

function updateLiveControls() {
  const available = !liveUnavailable() || live.status === 'exploring';
  const usable = available && !playing;
  if (preview.inert === usable) {
    preview.inert = !usable;
    if (usable) preview.contentWindow.postMessage({ type: 'frame-review:live:unlock', frame: live.frame }, '*');
  }
  preview.tabIndex = usable ? 0 : -1;
  const reset = find('open-live');
  reset.hidden = live.status !== 'exploring' && live.status !== 'error';
  const label = live.status === 'error' ? 'Retry replay' : 'Return to walkthrough';
  reset.querySelector('span').textContent = label;
  reset.title = label;
  const status = find('live-status');
  const message = live.status === 'exploring' ? 'Exploring live draft'
    : live.status === 'error' ? 'Replay failed'
    : available ? 'Live draft' : 'Restoring…';
  if (status.textContent !== message) status.textContent = message;
}

function liveFailure(detail) {
  clearTimeout(live.timeout);
  live.requested = null;
  live.status = 'error';
  const error = find('preview-error');
  const note = saved.notes.find(note => note.id === selected);
  const at = note ? 'note ' + note.number + ' at ' : '';
  error.textContent = 'Couldn’t restore ' + at + timecode(currentFrame) + '. ' + detail;
  error.hidden = false;
  pause();
  paintPins();
}

function mountLive() {
  clearTimeout(live.timeout);
  live.status = 'loading';
  live.connected = false;
  find('preview-error').hidden = true;
  live.frame = -1;
  live.requested = null;
  const frame = preview.cloneNode(false);
  frame.inert = true;
  frame.src = versionUrl + '/live/' + project.sourcePath.split('/').map(encodeURIComponent).join('/');
  let loaded = false;
  frame.addEventListener('load', () => {
    if (frame !== preview) return;
    if (loaded) liveFailure('The draft navigated away from the walkthrough.');
    loaded = true;
  });
  preview.replaceWith(frame);
  preview = frame;
  // Preserve the design viewport before the draft runs any scripts.
  fitFrame(preview, find('stage'));
  live.timeout = setTimeout(() => liveFailure('The draft did not finish loading.'), 10000);
}

function restoreLiveFrame() {
  if (!live.walkthrough) {
    if (live.status === 'error') loadLive();
    updateTransport();
    return;
  }
  if (live.requested !== null) return;
  if (live.status === 'exploring' || live.status === 'error' || live.frame > currentFrame) mountLive();
  if (!live.connected || live.frame === currentFrame) {
    updateTransport();
    return;
  }
  live.status = 'restoring';
  find('preview-error').hidden = true;
  const id = live.requested = (live.sequence ?? 0) + 1;
  live.sequence = id;
  preview.contentWindow.postMessage({ type: 'frame-review:live:seek', id, frame: currentFrame,
    walkthrough: live.frame < 0 ? live.walkthrough : undefined }, '*');
  clearTimeout(live.timeout);
  live.timeout = setTimeout(() => liveFailure('The draft did not finish replaying.'), 10000);
  updateTransport();
}

async function loadLive() {
  live.status = 'loading';
  find('preview-error').hidden = true;
  updateTransport();
  try {
    const response = await fetch(versionUrl + '/companion.json', { signal: AbortSignal.timeout(15000) });
    if (!response.ok) throw new Error('Could not load the walkthrough companion.');
    const walkthrough = await response.json();
    if (walkthrough.schema !== 1 || walkthrough.sourceDigest !== project.sourceDigest) {
      throw new Error('The walkthrough does not match this draft revision.');
    }
    live.walkthrough = walkthrough;
    mountLive();
  } catch (error) {
    liveFailure(error.message);
  }
}

if (live) {
  preview.title = 'Live draft';
  find('stage').classList.add('live-preview');
  find('live-status').hidden = false;
  addEventListener('message', event => {
    if (event.source !== preview.contentWindow || event.origin !== 'null') return;
    const data = event.data;
    if (data?.type === 'frame-review:live:ready' && live.status === 'loading') {
      clearTimeout(live.timeout);
      live.connected = true;
      restoreLiveFrame();
    } else if (data?.type === 'frame-review:live:exploring' && live.status === 'restored') {
      live.status = 'exploring';
      stopPlacing();
      updateTransport();
      paintPins();
    } else if (live.requested !== null && data?.id === live.requested) {
      if (data.type === 'frame-review:live:error') {
        liveFailure(data.detail);
      } else if (data.type === 'frame-review:live:restored') {
        clearTimeout(live.timeout);
        live.requested = null;
        live.status = 'restored';
        live.frame = data.frame;
        restoreLiveFrame();
        paintPins();
      }
    }
  });
  ready = true;
  loadLive();
} else if (capture) {
  preview.hidden = true;
  find('open-live').hidden = true;
  capture.hidden = false;
  capture.addEventListener('error', showPreviewError);
  capture.addEventListener('loadeddata', () => {
    if (Math.abs(capture.duration * fps - duration) > .5
        || capture.videoWidth !== project.width + project.width % 2
        || capture.videoHeight !== project.height + project.height % 2) {
      showPreviewError();
      return;
    }
    // The encoder pads odd dimensions. Clip that last row or column to the actual viewport.
    find('stage').classList.add('captured');
    capture.style.width = capture.videoWidth / project.width * 100 + '%';
    capture.style.height = capture.videoHeight / project.height * 100 + '%';
    previewReady();
  }, { once: true });
  capture.addEventListener('seeked', () => {
    updateTransport();
    paintPins();
  });
  capture.src = versionUrl + '/capture.mp4?playback=1';
} else {
  const loadTimeout = setTimeout(showPreviewError, 5000);
  addEventListener('message', event => {
    if (event.source !== preview.contentWindow) return;
    if (event.data?.type === 'frame-review:ready') {
      clearTimeout(loadTimeout);
      previewReady();
    } else if (event.data?.type === 'frame-review:error') showPreviewError();
  });
  fetchAnimation(project.hasSeparatePreview ? '/animation?preview=1' : '/animation').then(animation => {
    if (!project.hasSeparatePreview) original = animation;
    preview.srcdoc = animation.replace(/<\/body>/i, '<script>' + bridge + '<' + '/script></body>');
  }).catch(showPreviewError);
}
