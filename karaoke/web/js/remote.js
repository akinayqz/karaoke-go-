import { connect, clock, keyName, shiftName, vocalName } from './sync.js';

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

const input = $('.search input');
const clearButton = $('.clear');
const menu = $('.menu');
const count = $('.count');
const scroller = $('.side-scroll');
const note = $('.note');
const resultList = $('.results');
const queueList = $('.queue');
const playing = $('.playing');
const scrub = $('.scrub');
const chooser = $('.chooser');
const chooserInput = $('.chooser-search input');
const chooserNote = $('.chooser-note');
const choiceList = $('.choices');

const stroke = (path) =>
  `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${path}"/></svg>`;
const ICONS = {
  add: stroke('M5 12h14M12 5v14'),
  check: stroke('m5 12.5 4.5 4.5L19 7.5'),
  remove: stroke('m7 7 10 10M17 7 7 17'),
  grip: stroke('M5 9.5h14M5 14.5h14'),
};

const KEY_RANGE = 6;
const TIMING_STEP = 0.2; // seconds the lyrics move per press

let state = null;
let anchor = { position: 0, duration: 0, at: 0 }; // last position heard from the display
let scrubbing = null;
let found = null; // search results; null shows saved songs instead
let saved = [];
let searches = 0;
let sorting = false;
let counted = null; // songs in the queue at the last render
let source = 'bili';
try {
  if (localStorage.getItem('karaoke.source') === 'yt') source = 'yt';
} catch {}

const room = connect('remote', (message) => {
  if (message.type === 'tick') {
    anchor = { position: message.position, duration: message.duration, at: performance.now() };
  } else if (message.type === 'state') {
    const sameSong = state?.current?.id === message.current?.id;
    if (!sameSong || message.position !== anchor.position) {
      anchor = { position: message.position, duration: message.duration, at: performance.now() };
    }
    state = message;
    render();
  }
});

// ── helpers ─────────────────────────────────────────────────────────────────

const percent = (fraction) => `${Math.round((fraction || 0) * 100)}%`;

function setText(element, text) {
  if (element.textContent !== text) element.textContent = text;
}

// Keyed list update: rows keep their elements, so images and drags survive.
function reconcile(list, items, keyOf, create, update) {
  const old = new Map([...list.children].map((element) => [element.dataset.key, element]));
  let previous = null;
  items.forEach((item, index) => {
    const key = keyOf(item);
    let element = old.get(key);
    if (element) old.delete(key);
    else {
      element = create(item);
      element.dataset.key = key;
    }
    update(element, item, index);
    const expected = previous ? previous.nextSibling : list.firstChild;
    if (element !== expected) list.insertBefore(element, expected);
    previous = element;
  });
  for (const element of old.values()) element.remove();
}

function render() {
  if (!state) return;
  renderStage();
  if (!sorting) renderQueue();
  renderCount();
  renderResults();
}

// ── now playing ─────────────────────────────────────────────────────────────

function renderStage() {
  const song = state.current && state.songs[state.current.song];
  playing.hidden = !song;
  $('.empty').hidden = Boolean(song);
  if (!song) return;

  setText($('.title .wipe'), song.title);
  setText($('.by'), song.uploader);

  const status = $('.status');
  let text = '';
  if (song.status === 'downloading') text = `Downloading ${percent(song.progress)}`;
  else if (song.status === 'pending') text = 'Waiting to download';
  else if (!state.displays) text = 'No screen is connected.';
  else if (song.stems === 'splitting') text = `Separating vocals ${percent(song.stemsProgress)}`;
  status.hidden = !text;
  if (status.dataset.text !== text) {
    status.dataset.text = text;
    status.textContent = text;
    if (text === 'No screen is connected.') {
      const link = Object.assign(document.createElement('a'), { href: '/display', target: '_blank', textContent: 'Open the display' });
      status.append(' ', link);
    }
  }

  $('.icon-play').toggleAttribute('hidden', !state.paused);
  $('.icon-pause').toggleAttribute('hidden', state.paused);
  $('.toggle').setAttribute('aria-label', state.paused ? 'Play' : 'Pause');

  const key = $('.key-value');
  setText(key, keyName(state.key));
  key.classList.toggle('is-shifted', state.key !== 0);

  for (const button of $$('.meter button')) {
    const level = Number(button.dataset.level);
    button.classList.toggle('is-lit', level > 0 ? state.vocal >= level : state.vocal === 0);
    button.setAttribute('aria-checked', String(level === state.vocal));
  }
  setText($('.vocal-value'), vocalName(state.vocal));

  // Lyrics belong to the song: found for it, switched and timed for it.
  const lyrics = song.lyrics || { state: 'none' };
  const hasLyrics = lyrics.state === 'ready';
  const choose = $('.lyrics-choose');
  setText(choose, hasLyrics ? 'Change' : lyrics.state === 'missing' ? 'Looking…' : 'Find');
  choose.disabled = lyrics.state === 'missing';
  $('.lyrics-switch').hidden = !hasLyrics;
  $('.lyrics-switch').setAttribute('aria-checked', String(hasLyrics && lyrics.show));
  $('.timing-control').hidden = !(hasLyrics && lyrics.show);
  const timing = $('.timing-value');
  setText(timing, shiftName(lyrics.offset || 0));
  timing.classList.toggle('is-shifted', shiftName(lyrics.offset || 0) !== '0');

  // Only Bilibili songs have bullet comments.
  $('.comments-control').hidden = !song.comments;
  $('.comments-control .switch').setAttribute('aria-checked', String(state.comments));
}

let shownSecond = -1;
function frame() {
  requestAnimationFrame(frame);
  const song = state?.current && state.songs[state.current.song];
  if (!song) return;
  const duration = anchor.duration || song.duration || 0;
  const elapsed = (performance.now() - anchor.at) / 1000;
  const moving = !state.paused && state.displays > 0 && song.status === 'ready' && elapsed < 2.5;
  const position = Math.max(0, Math.min(duration, scrubbing ?? anchor.position + (moving ? elapsed : 0)));

  playing.style.setProperty('--sung', duration ? (position / duration).toFixed(4) : '0');
  const second = Math.round(position);
  if (second !== shownSecond) {
    shownSecond = second;
    setText($('.elapsed'), clock(position));
    scrub.setAttribute('aria-valuenow', String(second));
    scrub.setAttribute('aria-valuetext', clock(position));
  }
  setText($('.total'), clock(duration));
  scrub.setAttribute('aria-valuemax', String(Math.round(duration)));
}
requestAnimationFrame(frame);

function seek(position) {
  position = Math.max(0, Math.min(anchor.duration, position));
  anchor = { ...anchor, position, at: performance.now() };
  room.send({ type: 'seek', position });
}

function scrubTo(event) {
  const box = scrub.getBoundingClientRect();
  return Math.max(0, Math.min(1, (event.clientX - box.left) / box.width)) * anchor.duration;
}

scrub.addEventListener('pointerdown', (event) => {
  if (!anchor.duration) return;
  scrub.setPointerCapture(event.pointerId);
  scrubbing = scrubTo(event);
});
scrub.addEventListener('pointermove', (event) => {
  if (scrubbing !== null) scrubbing = scrubTo(event);
});
scrub.addEventListener('pointerup', () => {
  if (scrubbing === null) return;
  seek(scrubbing);
  scrubbing = null;
});
scrub.addEventListener('pointercancel', () => {
  scrubbing = null;
});
scrub.addEventListener('keydown', (event) => {
  const step = { ArrowLeft: -5, ArrowRight: 5 }[event.key];
  if (!step) return;
  event.preventDefault();
  seek(anchor.position + (performance.now() - anchor.at) / 1000 + step);
});

// Controls answer at once; the room confirms a moment later.
function set(change, message) {
  if (!state) return;
  Object.assign(state, change);
  renderStage();
  room.send(message);
}

const setKey = (value) => {
  value = Math.max(-KEY_RANGE, Math.min(KEY_RANGE, value));
  set({ key: value }, { type: 'key', value });
};

$('.restart').addEventListener('click', () => seek(0));
$('.skip').addEventListener('click', () => room.send({ type: 'skip' }));
$('.toggle').addEventListener('click', () => set({ paused: !state.paused }, { type: state.paused ? 'play' : 'pause' }));
$('.key-down').addEventListener('click', () => setKey(state.key - 1));
$('.key-up').addEventListener('click', () => setKey(state.key + 1));
$('.key-value').addEventListener('click', () => setKey(0));
for (const button of $$('.meter button')) {
  const value = Number(button.dataset.level);
  button.addEventListener('click', () => set({ vocal: value }, { type: 'vocal', value }));
}

$('.comments-control .switch').addEventListener('click', () => {
  const value = !state.comments;
  set({ comments: value }, { type: 'comments', value });
});

// ── lyrics ──────────────────────────────────────────────────────────────────

const playingSong = () => state?.current && state.songs[state.current.song];

function setLyrics(change) {
  const song = playingSong();
  if (song?.lyrics?.state !== 'ready') return;
  Object.assign(song.lyrics, change);
  renderStage();
  room.send({ type: 'lyrics', song: song.key, ...change });
}

const moveLyrics = (by) => {
  const offset = playingSong()?.lyrics?.offset || 0;
  setLyrics({ offset: Math.round((offset + by) * 100) / 100 });
};

// A press moves the lyrics one step; holding keeps them moving.
function repeating(button, action) {
  let timer = 0;
  const stop = () => {
    clearTimeout(timer);
    clearInterval(timer);
  };
  button.addEventListener('pointerdown', (event) => {
    if (event.button) return;
    action();
    stop();
    timer = setTimeout(() => {
      timer = setInterval(action, 90);
    }, 420);
  });
  for (const end of ['pointerup', 'pointerleave', 'pointercancel']) button.addEventListener(end, stop);
  button.addEventListener('click', (event) => {
    if (event.detail === 0) action(); // from the keyboard
  });
}

$('.lyrics-switch').addEventListener('click', () => setLyrics({ show: !playingSong().lyrics.show }));
repeating($('.timing-down'), () => moveLyrics(-TIMING_STEP));
repeating($('.timing-up'), () => moveLyrics(TIMING_STEP));
$('.timing-value').addEventListener('click', () => setLyrics({ offset: 0 }));

// The chooser lists every set of lyrics the sources offer for the song.
let choosingFor = null;
let lookups = 0;

function noteChoices(text = '') {
  chooserNote.hidden = !text;
  chooserNote.textContent = text;
}

async function findLyrics(query = '') {
  const mine = ++lookups;
  choiceList.replaceChildren();
  noteChoices('Searching…');
  let results = [];
  let message = '';
  try {
    const response = await fetch(`/api/lyrics?song=${encodeURIComponent(choosingFor.key)}&q=${encodeURIComponent(query)}`);
    const body = await response.json();
    if (!response.ok) throw new Error(body.error);
    if (mine !== lookups) return;
    if (!query) chooserInput.value = body.query;
    results = body.results;
    if (!results.length) message = 'No lyrics found. Try the song’s name and the singer.';
  } catch (error) {
    message = error.message || 'Search failed. Check the connection and try again.';
  }
  if (mine !== lookups) return;
  noteChoices(message);
  const inUse = choosingFor.lyrics?.key;
  choiceList.replaceChildren(...results.map((choice) => {
    const row = document.createElement('li');
    row.innerHTML =
      '<button type="button" class="choice"><span class="what"><span class="name"></span>' +
      '<span class="sub"><span class="len"></span><span class="who"></span><span class="from"></span></span></span><span class="mark"></span></button>';
    $('.name', row).textContent = choice.name;
    $('.len', row).textContent = clock(choice.duration);
    $('.who', row).textContent = choice.artist;
    $('.from', row).textContent = choice.source === 'netease' ? 'NetEase' : 'LRCLIB';
    if (`${choice.source}:${choice.id}` === inUse) {
      $('.mark', row).innerHTML = ICONS.check;
      $('.choice', row).setAttribute('aria-current', 'true');
    }
    $('.choice', row).addEventListener('click', (event) => useLyrics(choice, event.currentTarget));
    return row;
  }));
}

async function useLyrics(choice, button) {
  const mine = ++lookups;
  button?.classList.add('is-loading');
  noteChoices('');
  let message = '';
  try {
    const response = await fetch('/api/lyrics', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ song: choosingFor.key, ...choice }),
    });
    if (!response.ok) message = (await response.json()).error;
  } catch {
    message = 'That did not go through. Check the connection and try again.';
  }
  if (mine !== lookups) return;
  button?.classList.remove('is-loading');
  if (message) noteChoices(message);
  else chooser.close();
}

$('.lyrics-choose').addEventListener('click', () => {
  choosingFor = playingSong();
  if (!choosingFor) return;
  chooserInput.value = '';
  chooser.showModal();
  findLyrics();
});
$('.chooser-search').addEventListener('submit', (event) => {
  event.preventDefault();
  chooserInput.blur();
  findLyrics(chooserInput.value.trim());
});
$('.no-lyrics').addEventListener('click', () => useLyrics({ source: null }));
$('.chooser-close').addEventListener('click', () => chooser.close());
chooser.addEventListener('click', (event) => {
  if (event.target === chooser) chooser.close(); // a tap outside the box
});
chooser.addEventListener('close', () => {
  lookups++;
  choosingFor = null;
});

// ── up next ─────────────────────────────────────────────────────────────────

function renderQueue() {
  $('.upnext').hidden = state.queue.length === 0;
  reconcile(
    queueList,
    state.queue,
    (entry) => entry.id,
    () => {
      const row = document.createElement('li');
      row.className = 'row';
      row.innerHTML =
        '<span class="n"></span><div class="what"><span class="name"></span><span class="sub"><span class="len"></span><span class="who"></span></span></div>' +
        `<button type="button" class="remove">${ICONS.remove}</button><button type="button" class="grip">${ICONS.grip}</button>`;
      return row;
    },
    (row, entry, index) => {
      const song = state.songs[entry.song];
      setText($('.n', row), String(index + 1));
      setText($('.name', row), song.title);

      let label = clock(song.duration);
      let tone = '';
      if (song.status === 'downloading') [label, tone] = [`Downloading ${percent(song.progress)}`, 'is-working'];
      else if (song.status === 'pending') label = 'Waiting';
      else if (song.status === 'error') [label, tone] = ['Download failed', 'is-failed'];
      const length = $('.len', row);
      setText(length, label);
      length.className = `len ${tone}`.trim();

      const who = $('.who', row);
      const failed = song.status === 'error';
      if (failed !== (who.dataset.failed === 'true')) {
        who.dataset.failed = String(failed);
        who.textContent = '';
        if (failed) who.append(Object.assign(document.createElement('button'), { type: 'button', className: 'retry', textContent: 'Try again' }));
      }
      if (!failed) setText(who, song.uploader);
      who.title = failed ? song.error : '';

      $('.remove', row).setAttribute('aria-label', `Remove ${song.title}`);
      $('.grip', row).setAttribute('aria-label', `Move ${song.title}`);
    }
  );
}

// The queue button carries the number of songs, and nods when one joins.
function renderCount() {
  const total = state.queue.length + (state.current ? 1 : 0);
  setText(count, total ? String(total) : '');
  menu.setAttribute('aria-label', total ? `Queue, ${total} ${total === 1 ? 'song' : 'songs'}` : 'Queue');
  if (counted !== null && total > counted) {
    count.classList.remove('is-bumped');
    void count.offsetWidth; // restart the animation
    count.classList.add('is-bumped');
  }
  counted = total;
}

queueList.addEventListener('click', (event) => {
  const row = event.target.closest('.row');
  if (!row) return;
  const id = row.dataset.key;
  if (event.target.closest('.remove')) {
    state.queue = state.queue.filter((entry) => entry.id !== id);
    renderQueue();
    renderCount();
    room.send({ type: 'remove', id });
  } else if (event.target.closest('.retry')) {
    const entry = state.queue.find((e) => e.id === id);
    if (entry) room.send({ type: 'retry', song: entry.song });
  }
});

// Drag a row by its grip. Other rows slide out of the way as it passes.
queueList.addEventListener('pointerdown', (event) => {
  const grip = event.target.closest('.grip');
  const rows = [...queueList.children];
  if (!grip || sorting || rows.length < 2) return;
  event.preventDefault();

  const row = grip.closest('.row');
  const from = rows.indexOf(row);
  const tops = rows.map((r) => r.offsetTop);
  const heights = rows.map((r) => r.offsetHeight);
  const startY = event.clientY + scroller.scrollTop;
  let pointerY = event.clientY;
  let to = from;
  let raf = 0;

  sorting = true;
  grip.setPointerCapture(event.pointerId);
  queueList.classList.add('is-sorting');
  row.classList.add('is-dragging');

  const place = () => {
    const delta = pointerY + scroller.scrollTop - startY;
    const centre = tops[from] + heights[from] / 2 + delta;
    to = rows.filter((r, i) => i !== from && tops[i] + heights[i] / 2 < centre).length;
    rows.forEach((r, i) => {
      let shift = delta;
      if (i !== from) {
        shift = from < to && i > from && i <= to ? -heights[from] : from > to && i >= to && i < from ? heights[from] : 0;
      }
      r.style.transform = shift ? `translateY(${shift}px)` : '';
    });
  };

  const follow = () => {
    const edge = 72;
    const box = scroller.getBoundingClientRect();
    if (pointerY < box.top + edge) scroller.scrollTop -= 10;
    else if (pointerY > box.bottom - edge) scroller.scrollTop += 10;
    place();
    raf = requestAnimationFrame(follow);
  };

  const move = (e) => {
    pointerY = e.clientY;
  };

  const drop = () => {
    cancelAnimationFrame(raf);
    grip.removeEventListener('pointermove', move);
    grip.removeEventListener('pointerup', drop);
    grip.removeEventListener('pointercancel', drop);
    queueList.classList.remove('is-sorting');
    row.classList.remove('is-dragging');
    rows.forEach((r) => (r.style.transform = ''));
    sorting = false;

    const id = row.dataset.key;
    const index = state.queue.findIndex((entry) => entry.id === id);
    if (index >= 0 && to !== from) {
      const [entry] = state.queue.splice(index, 1);
      state.queue.splice(to, 0, entry);
      room.send({ type: 'move', id, to });
    }
    renderQueue();
  };

  grip.addEventListener('pointermove', move);
  grip.addEventListener('pointerup', drop);
  grip.addEventListener('pointercancel', drop);
  raf = requestAnimationFrame(follow);
});

// ── finding songs ───────────────────────────────────────────────────────────

function setNote(text = '') {
  note.hidden = !text;
  note.textContent = text;
}

function renderResults() {
  const queued = new Set(state ? [state.current, ...state.queue].filter(Boolean).map((entry) => entry.song) : []);
  reconcile(
    resultList,
    found ?? saved,
    (item) => `${item.source}:${item.id}`,
    () => {
      const row = document.createElement('li');
      row.innerHTML =
        '<button type="button" class="result"><img class="thumb" alt="" loading="lazy"><span class="what"><span class="name"></span>' +
        '<span class="sub"><span class="len"></span><span class="who"></span></span></span><span class="mark"></span></button>';
      return row;
    },
    (row, item) => {
      const image = $('.thumb', row);
      if (image.getAttribute('src') !== item.thumb && item.thumb) image.src = item.thumb;
      setText($('.name', row), item.title);
      setText($('.len', row), clock(item.duration));
      setText($('.who', row), item.uploader);

      const isQueued = queued.has(`${item.source}:${item.id}`);
      const button = $('.result', row);
      if (button.classList.contains('is-queued') !== isQueued || !$('.mark', row).firstChild) {
        button.classList.toggle('is-queued', isQueued);
        $('.mark', row).innerHTML = isQueued ? ICONS.check : ICONS.add;
      }
      button.setAttribute('aria-label', isQueued ? `${item.title}, in the queue` : `Add ${item.title}`);
      button.onclick = () => {
        if (button.classList.contains('is-queued')) return;
        button.classList.add('is-queued');
        $('.mark', row).innerHTML = ICONS.check;
        const { id, title, uploader, duration, thumb } = item;
        room.send({ type: 'add', source: item.source, id, title, uploader, duration, thumb });
      };
    }
  );
}

async function loadSaved() {
  try {
    const response = await fetch('/api/saved');
    saved = (await response.json()).results || [];
  } catch {
    return;
  }
  if (found === null) {
    setNote(saved.length ? 'Saved songs' : '');
    renderResults();
  }
}

async function search() {
  const query = input.value.trim();
  if (!query) return;
  const mine = ++searches;
  found = [];
  setNote('Searching…');
  renderResults();
  let results = [];
  let message = '';
  try {
    const response = await fetch(`/api/search?source=${source}&q=${encodeURIComponent(query)}`);
    const body = await response.json();
    if (!response.ok) throw new Error(body.error);
    results = body.results;
    if (!results.length) message = 'No songs found. Try other words.';
  } catch (error) {
    message = error.message || 'Search failed. Check the connection and try again.';
  }
  if (mine !== searches) return;
  found = results;
  setNote(message);
  renderResults();
}

function showSaved() {
  searches++;
  found = null;
  setNote(saved.length ? 'Saved songs' : '');
  renderResults();
  loadSaved();
}

function paintSources() {
  for (const button of $$('.sources button')) {
    button.setAttribute('aria-checked', String(button.dataset.source === source));
  }
}

$('.search').addEventListener('submit', (event) => {
  event.preventDefault();
  input.blur();
  search();
});

input.addEventListener('focus', () => {
  if (found === null) loadSaved();
});

input.addEventListener('input', () => {
  clearButton.hidden = !input.value;
  if (!input.value.trim() && found !== null) showSaved();
});

function clearSearch() {
  input.value = '';
  clearButton.hidden = true;
  showSaved();
  window.scrollTo(0, 0);
}

clearButton.addEventListener('click', () => {
  clearSearch();
  input.focus();
});
input.addEventListener('keydown', (event) => {
  if (event.key === 'Escape' && input.value) {
    event.stopPropagation();
    clearSearch();
  }
});

for (const button of $$('.sources button')) {
  button.addEventListener('click', () => {
    source = button.dataset.source;
    try {
      localStorage.setItem('karaoke.source', source);
    } catch {}
    paintSources();
    if (input.value.trim()) search();
  });
}

paintSources();
loadSaved();
