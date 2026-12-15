import { connect, keyName, shiftName, vocalName } from './sync.js';
import { Engine } from './engine.js';
import { Bullets } from './bullets.js';
import { Lyrics } from './lyrics.js';

const $ = (selector) => document.querySelector(selector);
const body = document.body;
const video = $('#video');
const engine = new Engine();
const bullets = new Bullets($('.bullets'));
const lyrics = new Lyrics($('.lyrics'));

let state = null;
let unlocked = false; // the browser has allowed sound
let loaded = null; // queue entry the engine holds or is loading
let ready = false; // its audio is decoded
let finished = false; // it ran to the end; waiting for the room to move on
let ticket = 0;
let upgrade = null; // entry whose separated vocals are being (or failed to be) swapped in
let bulletsFor = null; // entry whose bullet comments are loaded or loading
let lyricsFor = null; // entry and lyrics that are loaded or loading
let cardTimer = 0;
let toastTimer = 0;

const room = connect('display', (message) => {
  if (message.type === 'state') {
    announce(state, message);
    state = message;
    sync();
  } else if (message.type === 'seek' && ready) {
    finished = false;
    engine.seek(message.position);
    if (!state.paused) engine.play();
    follow();
    report();
  }
});

const songOf = (entry) => (entry ? state.songs[entry.song] : null);
const mediaOf = (song, file) => `/media/${song.source}/${song.id}/${file}`;

// ── follow the room ─────────────────────────────────────────────────────────

function sync() {
  if (!state) return;
  const entry = state.current;
  const song = songOf(entry);

  if (unlocked) {
    if (!entry || loaded !== entry.id) {
      unload();
      if (song?.status === 'ready') load(entry, song);
    } else if (ready) {
      engine.setKey(state.key);
      engine.setVocal(state.vocal);
      if (state.paused) engine.pause();
      else if (!finished) engine.play();
      if (song.stems === 'ready' && engine.mode === 'mix' && upgrade !== entry.id) swapInStems(entry, song);
      syncBullets(entry, song);
      syncLyrics(entry, song);
    }
  }
  paint();
}

function unload() {
  if (loaded === null) return;
  ticket++;
  loaded = null;
  ready = false;
  finished = false;
  bulletsFor = null;
  bullets.clear();
  dropLyrics();
  engine.reset();
  pace(0);
  video.pause();
  video.removeAttribute('src');
  video.load();
}

async function load(entry, song) {
  const mine = ++ticket;
  loaded = entry.id;
  ready = false;
  finished = false;
  video.src = mediaOf(song, 'video.mp4');

  let buffers;
  try {
    buffers = await engine.decode(
      song.stems === 'ready'
        ? { inst: mediaOf(song, 'instrumental.m4a'), vocals: mediaOf(song, 'vocals.m4a') }
        : { mix: mediaOf(song, 'audio.m4a') }
    );
  } catch (error) {
    console.error(error);
    if (mine === ticket) room.send({ type: 'ended', id: entry.id });
    return;
  }
  if (mine !== ticket) return;

  engine.use(buffers);
  // A reopened display picks the song up where the room last heard it.
  const resumeAt = state.position > 3 && state.position < engine.duration - 5 ? state.position : 0;
  engine.seek(resumeAt);
  ready = true;
  sync();
  flashCard();
}

async function swapInStems(entry, song) {
  const mine = ticket;
  upgrade = entry.id;
  try {
    const buffers = await engine.decode({
      inst: mediaOf(song, 'instrumental.m4a'),
      vocals: mediaOf(song, 'vocals.m4a'),
    });
    if (mine === ticket && loaded === entry.id) engine.use(buffers);
  } catch (error) {
    console.error(error);
  }
}

function syncBullets(entry, song) {
  if (!state.comments || !song.comments) {
    if (bulletsFor) bullets.clear();
    bulletsFor = null;
    return;
  }
  if (bulletsFor === entry.id) return;
  bulletsFor = entry.id;
  fetch(mediaOf(song, 'comments.json'))
    .then((response) => (response.ok ? response.json() : []))
    .then((items) => {
      if (bulletsFor === entry.id) bullets.load(items);
    })
    .catch(() => {});
}

function syncLyrics(entry, song) {
  const chosen = song.lyrics;
  if (chosen?.state !== 'ready' || !chosen.show) return dropLyrics();
  lyrics.offset = chosen.offset;
  const wanted = `${entry.id} ${chosen.key}`;
  if (lyricsFor === wanted) return;
  lyricsFor = wanted;
  fetch(mediaOf(song, 'lyrics.json'), { cache: 'no-cache' })
    .then((response) => (response.ok ? response.json() : {}))
    .then((saved) => {
      if (lyricsFor !== wanted) return;
      lyrics.load(saved.lines || []);
      body.classList.add('has-lyrics');
    })
    .catch(() => {});
}

function dropLyrics() {
  if (lyricsFor) lyrics.clear();
  lyricsFor = null;
  body.classList.remove('has-lyrics');
}

engine.onended = () => {
  finished = true;
  if (loaded) room.send({ type: 'ended', id: loaded });
};

function report() {
  if (ready && loaded) {
    room.send({ type: 'tick', id: loaded, position: engine.position, duration: engine.duration });
  }
}

// The picture follows the sound: jump for a large gap, and for a small one run
// the video a little fast or slow until it has caught up. Every change of
// speed costs the video about 30 ms (measured in Chrome and Safari), so the
// speed changes twice per correction, not continuously, and gaps smaller than
// that cost are left alone.
const TOLERANCE = 0.04;
let chase = 0; // 1 while running fast to catch up, -1 while running slow, 0 at normal speed

function pace(direction) {
  if (chase === direction) return;
  chase = direction;
  video.playbackRate = 1 + direction * 0.06;
}

function follow() {
  if (!ready || !video.currentSrc || video.error || video.readyState < 1 || video.seeking) return;
  const target = Math.max(0, engine.position - engine.latency);
  if (!engine.playing) {
    if (!video.paused) video.pause();
    pace(0);
    if (Math.abs(video.currentTime - target) > 0.08) video.currentTime = target;
    return;
  }
  if (target >= (video.duration || Infinity) - 0.1) return;
  if (video.paused) video.play().catch(() => {});
  const drift = video.currentTime - target;
  if (Math.abs(drift) > 0.35) {
    pace(0);
    video.currentTime = target + 0.05; // a jump takes about this long to land
  } else if (chase === 0) {
    if (Math.abs(drift) > TOLERANCE) pace(drift < 0 ? 1 : -1);
  } else if (drift * chase > -0.004) {
    pace(0);
  }
}

setInterval(() => {
  follow();
  paintNext();
}, 200);
setInterval(report, 1000);

function frame() {
  requestAnimationFrame(frame);
  if (!ready) return;
  const heard = engine.position - engine.latency;
  bullets.tick(heard, engine.playing);
  lyrics.tick(heard);
}
requestAnimationFrame(frame);

// ── what is on screen ───────────────────────────────────────────────────────

function paint() {
  const entry = state.current;
  const song = songOf(entry);
  $('.idle').hidden = Boolean(entry);
  $('.address').textContent = state.remote.replace(/^https?:\/\//, '').replace(/\/$/, '');
  body.classList.toggle('is-blank', !ready);

  let status = '';
  if (song) {
    $('.card .title').textContent = song.title;
    $('.card .by').textContent = song.uploader;
    if (song.status === 'downloading') status = `Downloading ${Math.round(song.progress * 100)}%`;
    else if (song.status === 'pending') status = 'Waiting to download';
    else if (!ready) status = unlocked ? 'Loading' : '';
    else if (state.paused) status = 'Paused';
  }
  $('.card .status').textContent = status;
  body.classList.toggle('hold-card', Boolean(song) && (Boolean(status) || !ready));
  paintCard();
  paintNext();
}

function paintCard() {
  const show = Boolean(state?.current) && (body.classList.contains('hold-card') || cardTimer !== 0);
  body.classList.toggle('show-card', show);
}

function flashCard() {
  clearTimeout(cardTimer);
  cardTimer = setTimeout(() => {
    cardTimer = 0;
    paintCard();
  }, 7000);
  paintCard();
}

function paintNext() {
  const next = $('.next');
  const upcoming = state && songOf(state.queue[0]);
  const left = engine.duration - engine.position;
  const show = Boolean(upcoming) && ready && left < 20;
  if (show) next.querySelector('strong').textContent = upcoming.title;
  next.hidden = !show;
}

function announce(before, after) {
  if (!before || !after.current || before.current?.id !== after.current.id) return;
  if (before.key !== after.key) toast(`Key ${keyName(after.key)}`);
  else if (before.vocal !== after.vocal) toast(`Vocals ${vocalName(after.vocal)}`);
  else if (before.comments !== after.comments) toast(`Bullet comments ${after.comments ? 'on' : 'off'}`);
  else {
    const was = before.songs[before.current.song]?.lyrics;
    const now = after.songs[after.current.song].lyrics;
    if (was?.state !== 'ready' || now?.state !== 'ready' || was.key !== now.key) return;
    if (was.show !== now.show) toast(`Lyrics ${now.show ? 'on' : 'off'}`);
    else if (was.offset !== now.offset) toast(`Lyrics ${shiftName(now.offset)} s`);
  }
}

function toast(text) {
  const element = $('.toast');
  element.textContent = text;
  element.classList.add('is-shown');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => element.classList.remove('is-shown'), 1800);
}

// ── start-up, keyboard, pointer ─────────────────────────────────────────────

async function boot() {
  await engine.init();
  const start = () => {
    unlocked = true;
    $('.gate').hidden = true;
    sync();
  };
  await Promise.race([engine.ctx.resume(), new Promise((resolve) => setTimeout(resolve, 400))]);
  if (engine.ctx.state === 'running') return start();

  const gate = $('.gate');
  gate.hidden = false;
  gate.focus();
  gate.addEventListener('click', async () => {
    await engine.ctx.resume();
    start();
  }, { once: true });
}

document.addEventListener('keydown', (event) => {
  if (event.metaKey || event.ctrlKey || event.altKey || !unlocked) return;
  if (event.key === ' ') {
    event.preventDefault();
    if (state?.current) room.send({ type: state.paused ? 'play' : 'pause' });
  } else if (event.key === 'ArrowRight' || event.key.toLowerCase() === 'n') {
    room.send({ type: 'skip' });
  } else if (event.key.toLowerCase() === 'f') {
    toggleFullscreen();
  }
});
document.addEventListener('dblclick', toggleFullscreen);

function toggleFullscreen() {
  if (document.fullscreenElement) document.exitFullscreen();
  else document.documentElement.requestFullscreen?.().catch(() => {});
}

let quietTimer = 0;
document.addEventListener('mousemove', () => {
  body.classList.remove('is-quiet');
  clearTimeout(quietTimer);
  quietTimer = setTimeout(() => body.classList.add('is-quiet'), 2500);
});

boot().catch((error) => {
  console.error(error);
  const gate = $('.gate');
  gate.querySelector('span').textContent = 'Sound could not start. Click to reload.';
  gate.hidden = false;
  gate.addEventListener('click', () => location.reload());
});
