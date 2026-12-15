// The remote's frame: a queue panel that slides away, and a light or dark theme.
// boot.js has already set both on <html>; this keeps them in step with the buttons.

const root = document.documentElement;
const $ = (selector) => document.querySelector(selector);
const menu = $('.menu');
const side = $('.side');
const main = $('.main');
const themeButton = $('.theme');

// Wide screens keep the queue beside the search; narrow ones lay it over the top.
const wide = matchMedia('(min-width: 48rem)');
const systemLight = matchMedia('(prefers-color-scheme: light)');

function recall(key) {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

function remember(key, value) {
  try {
    localStorage.setItem(key, value);
  } catch {}
}

// ── queue panel ─────────────────────────────────────────────────────────────

const queueOpen = () => root.dataset.queue === 'open';

function showQueue(open) {
  root.dataset.queue = open ? 'open' : 'closed';
  menu.setAttribute('aria-expanded', String(open));
  side.inert = !open;
  main.inert = open && !wide.matches;
}

menu.addEventListener('click', () => {
  showQueue(!queueOpen());
  if (wide.matches) remember('karaoke.queue', root.dataset.queue);
});

$('.veil').addEventListener('click', () => showQueue(false));

document.addEventListener('keydown', (event) => {
  if (document.querySelector('dialog[open]')) return; // Escape belongs to the dialog on top
  if (event.key === 'Escape' && queueOpen() && !wide.matches) {
    showQueue(false);
    menu.focus();
  }
});

wide.addEventListener('change', () => showQueue(wide.matches && recall('karaoke.queue') !== 'closed'));

showQueue(queueOpen());

// ── theme ───────────────────────────────────────────────────────────────────

function showTheme(theme) {
  root.dataset.theme = theme;
  themeButton.setAttribute('aria-label', `Switch to the ${theme === 'dark' ? 'light' : 'dark'} theme`);
  $('meta[name="theme-color"]').content = getComputedStyle(root).getPropertyValue('--ground').trim();
}

themeButton.addEventListener('click', () => {
  showTheme(root.dataset.theme === 'dark' ? 'light' : 'dark');
  remember('karaoke.theme', root.dataset.theme);
});

// Until a theme is picked by hand, follow the device.
systemLight.addEventListener('change', () => {
  if (!recall('karaoke.theme')) showTheme(systemLight.matches ? 'light' : 'dark');
});

showTheme(root.dataset.theme);
