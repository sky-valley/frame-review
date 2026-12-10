(() => {
  'use strict';

  const realTimeout = window.setTimeout.bind(window);
  const realFrame = window.requestAnimationFrame.bind(window);
  const post = (type, data = {}) => parent.postMessage({ type: 'frame-review:live:' + type, ...data }, '*');
  const pauseForBrowser = () => new Promise(resolve => realTimeout(resolve, 0));

  // Each mount starts with empty, frame-private storage, including on an opaque sandbox origin.
  function memoryStorage() {
    const entries = new Map();
    const api = {
      get length() { return entries.size; },
      key: index => [...entries.keys()][index] ?? null,
      getItem: key => entries.get(String(key)) ?? null,
      setItem(key, value) { entries.set(String(key), String(value)); },
      removeItem(key) { entries.delete(String(key)); },
      clear: () => entries.clear(),
    };
    return {
      api: new Proxy(api, {
        get: (target, key) => key in target ? target[key] : entries.get(key),
        set(_target, key, value) {
          api.setItem(key, value);
          return true;
        },
        deleteProperty(_target, key) {
          api.removeItem(key);
          return true;
        },
        has: (target, key) => key in target || entries.has(key),
        ownKeys: () => [...entries.keys()],
        getOwnPropertyDescriptor: (_target, key) => entries.has(key)
          ? { configurable: true, enumerable: true, writable: true, value: entries.get(key) }
          : undefined,
      }),
      snapshot: () => [...entries].sort(([a], [b]) => a === b ? 0 : a < b ? -1 : 1),
    };
  }

  const local = memoryStorage();
  const session = memoryStorage();
  Object.defineProperty(window, 'localStorage', { value: local.api });
  Object.defineProperty(window, 'sessionStorage', { value: session.api });

  // Bundle images also need CORS when the bit draws them onto an export canvas.
  const bundleUrl = new URL('./', document.currentScript.src);
  const imageSource = Object.getOwnPropertyDescriptor(HTMLImageElement.prototype, 'src');
  Object.defineProperty(HTMLImageElement.prototype, 'src', {
    ...imageSource,
    set(value) {
      if (this.crossOrigin === null) {
        const url = URL.parse(value, document.baseURI);
        if (url?.href.startsWith(bundleUrl.href)) this.crossOrigin = 'anonymous';
      }
      imageSource.set.call(this, value);
    },
  });

  let time = 0;
  let nextId = 0;
  let nextAnimationFrame = 1;
  const epoch = Date.UTC(2026, 0, 1);
  const RealDate = Date;
  window.Date = new Proxy(RealDate, {
    apply: () => new RealDate(epoch + time).toString(),
    construct: (target, args, receiver) => Reflect.construct(target, args.length ? args : [epoch + time], receiver),
    get: (target, key) => key === 'now' ? () => Math.floor(epoch + time) : Reflect.get(target, key),
  });
  Object.defineProperty(performance, 'now', { value: () => time });
  Object.defineProperty(performance, 'timeOrigin', { value: epoch });
  let seed = 0x3d91ab72;
  Math.random = () => {
    seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
    return seed / 0x100000000;
  };

  const timers = new Map();
  const frames = new Map();
  function schedule(repeat, callback, delay, args) {
    if (typeof callback !== 'function') throw new Error('Live replay timers need a function callback.');
    const interval = Math.max(1, Number(delay) || 0);
    timers.set(++nextId, { callback, args, due: time + interval, interval: repeat ? interval : 0 });
    return nextId;
  }
  window.setTimeout = (callback, delay, ...args) => schedule(false, callback, delay, args);
  window.setInterval = (callback, delay, ...args) => schedule(true, callback, delay, args);
  window.clearTimeout = window.clearInterval = id => timers.delete(Number(id));
  window.requestAnimationFrame = callback => {
    frames.set(++nextId, callback);
    return nextId;
  };
  window.cancelAnimationFrame = id => frames.delete(id);

  function advance(target) {
    for (let turns = 0; turns < 10_000; turns++) {
      let due = target + 1;
      let timerId;
      for (const [id, timer] of timers) {
        if (timer.due < due) {
          due = timer.due;
          timerId = id;
        }
      }
      const frameTime = nextAnimationFrame * 1000 / 60;
      if (frameTime <= target && frameTime < due) {
        time = frameTime;
        nextAnimationFrame++;
        for (const id of [...frames.keys()]) {
          const callback = frames.get(id);
          frames.delete(id);
          callback?.(time);
        }
      } else if (timerId !== undefined && due <= target) {
        time = due;
        const timer = timers.get(timerId);
        if (timer.interval) timer.due += timer.interval;
        else timers.delete(timerId);
        timer.callback.apply(window, timer.args);
      } else {
        time = target;
        return;
      }
    }
    throw new Error('The draft scheduled too many callbacks in a frame.');
  }

  // Track CSS and Web Animations against the same timeline while the walkthrough controls the page.
  const animations = new Map();
  function sampleAnimations() {
    const active = new Set(document.getAnimations());
    for (const animation of animations.keys()) {
      if (!active.has(animation)) animations.delete(animation);
    }
    for (const animation of active) {
      if (!animations.has(animation)) {
        if (animation.playState !== 'running' && !animation.pending) continue;
        animations.set(animation, time);
        animation.pause();
      }
      const end = animation.effect?.getComputedTiming().endTime ?? Infinity;
      animation.currentTime = Math.min(end, time - animations.get(animation));
      if (Number.isFinite(end) && animation.currentTime >= end) {
        animations.delete(animation);
        animation.finish();
      }
    }
  }

  const scriptedPointer = 0x3fffffff;
  let pointerTarget;
  let captured;
  let lastPointer;
  const heldKeys = new Set();
  const nativeCapture = Element.prototype.setPointerCapture;
  const nativeRelease = Element.prototype.releasePointerCapture;
  const nativeHas = Element.prototype.hasPointerCapture;
  Element.prototype.setPointerCapture = function(id) {
    if (id === scriptedPointer) captured = this;
    else nativeCapture.call(this, id);
  };
  Element.prototype.releasePointerCapture = function(id) {
    if (id === scriptedPointer) {
      if (captured === this) captured = null;
    } else nativeRelease.call(this, id);
  };
  Element.prototype.hasPointerCapture = function(id) {
    return id === scriptedPointer ? captured === this : nativeHas.call(this, id);
  };

  function visible(node) {
    return node?.getClientRects().length > 0 && getComputedStyle(node).visibility === 'visible';
  }

  function element(selector) {
    const nodes = document.querySelectorAll(selector);
    if (nodes.length !== 1 || !visible(nodes[0])) throw new Error('Expected one visible control for ' + selector + '.');
    return nodes[0];
  }

  function releasePointer(args) {
    const released = captured;
    pointerTarget = captured = lastPointer = null;
    released?.dispatchEvent(new PointerEvent('lostpointercapture', args));
  }

  function input(action) {
    const { type, selector, x, y, key } = action;
    if (type === 'click') {
      const target = element(selector);
      if (target.matches(':disabled, [aria-disabled="true"]')) throw new Error('Control is disabled: ' + selector + '.');
      target.scrollIntoView({ block: 'nearest', inline: 'nearest', behavior: 'instant' });
      target.click();
      return;
    }
    if (type === 'keydown' || type === 'keyup') {
      if (type === 'keydown') heldKeys.add(key);
      else heldKeys.delete(key);
      const code = key.length === 1 && /[a-z]/i.test(key) ? 'Key' + key.toUpperCase() : key;
      (document.activeElement ?? document.body).dispatchEvent(new KeyboardEvent(type, {
        key, code, bubbles: true, cancelable: true, composed: true,
      }));
      return;
    }
    const hit = document.elementFromPoint(x, y);
    if (type === 'pointerdown') {
      if (pointerTarget || !element(selector).contains(hit)) throw new Error('Gesture missed ' + selector + '.');
      pointerTarget = hit;
    }
    const target = captured ?? hit ?? pointerTarget;
    if (!pointerTarget || !target) throw new Error('The gesture has no active pointer.');
    const up = type === 'pointerup';
    const args = { pointerId: scriptedPointer, pointerType: 'mouse', isPrimary: true, clientX: x, clientY: y,
      button: type === 'pointermove' ? -1 : 0, buttons: up ? 0 : 1, bubbles: true, cancelable: true, composed: true };
    target.dispatchEvent(new PointerEvent(type, args));
    if (up) releasePointer(args);
    else lastPointer = args;
  }

  function snapshot(probes) {
    const values = probes.map(({ selector, read }) => {
      const nodes = [...document.querySelectorAll(selector)];
      if (read === 'count') return nodes.length;
      if (read === 'visible') return nodes.some(visible);
      return nodes.map(node => node.textContent.trim());
    });
    return JSON.stringify([local.snapshot(), session.snapshot(), values]);
  }

  let fault = null;
  addEventListener('error', event => {
    if (event.message || event.target?.matches?.('script, link[rel="stylesheet"]')) {
      fault ??= event.message || 'Could not load a draft script or stylesheet.';
    }
  }, true);
  addEventListener('unhandledrejection', event => { fault ??= String(event.reason); });

  async function step({ frame, fps, actions, probes }) {
    if (fault) throw new Error(fault);
    advance(frame * 1000 / fps);
    sampleAnimations();
    for (const action of actions) input(action);
    await Promise.resolve();
    sampleAnimations();
    if (fault) throw new Error(fault);
    return snapshot(probes);
  }

  // The recorder drives this same bridge in its isolated Chromium frame.
  window.frameReviewLive = { step, bounds: selector => element(selector).getBoundingClientRect().toJSON() };
  const ready = new Promise(resolve => {
    addEventListener('load', async () => {
      await document.fonts.ready;
      resolve();
      post('ready');
    }, { once: true });
  });

  let companion;
  let actionsByFrame;
  let checksByFrame;
  let expected;
  let current = -1;
  let busy = false;
  let exploring = false;
  let unlocked = false;
  async function restore({ frame, id, walkthrough }) {
    busy = true;
    unlocked = false;
    try {
      await ready;
      if (!companion) {
        companion = walkthrough;
        actionsByFrame = new Map(companion.events);
        checksByFrame = new Map(companion.checkpoints);
      }
      if (exploring || frame < current) throw new Error('The bit needs a fresh replay.');
      while (current < frame) {
        current++;
        if (checksByFrame.has(current)) expected = checksByFrame.get(current);
        const actual = await step({ frame: current, fps: companion.fps, actions: actionsByFrame.get(current) ?? [],
          probes: companion.probes });
        if (actual !== expected) throw new Error('State checkpoint did not match at frame ' + current + '.');
        if (current % 30 === 29) {
          await pauseForBrowser();
          if (fault) throw new Error(fault);
        }
      }
      post('restored', { id, frame });
    } catch (error) {
      post('error', { id, detail: String(error.message).slice(0, 240) });
    } finally {
      busy = false;
    }
  }
  addEventListener('message', event => {
    if (event.source !== parent || busy) return;
    const data = event.data;
    if (data?.type === 'frame-review:live:unlock') unlocked = data.frame === current;
    if (data?.type === 'frame-review:live:seek') restore(data);
  });

  function explore(event) {
    if (!unlocked || exploring || !event.isTrusted) return;
    exploring = true;
    post('exploring');
    if (lastPointer) {
      const args = { ...lastPointer, buttons: 0 };
      (captured ?? pointerTarget).dispatchEvent(new PointerEvent('pointercancel', args));
      releasePointer(args);
    }
    for (const key of heldKeys) input({ type: 'keyup', key });
    for (const animation of animations.keys()) animation.play();
    animations.clear();
    let previous;
    const tick = now => {
      advance(time + Math.min(100, now - (previous ?? now)));
      previous = now;
      realFrame(tick);
    };
    realFrame(tick);
  }

  for (const type of ['pointerdown', 'click', 'keydown', 'input', 'wheel', 'touchstart']) {
    addEventListener(type, explore, { capture: true });
  }
})();
