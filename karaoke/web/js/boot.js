// Runs before the remote is drawn, so it never flashes the wrong theme or layout.
// shell.js takes over from here.
(() => {
  const root = document.documentElement;
  const read = (key) => {
    try {
      return localStorage.getItem(key);
    } catch {
      return null;
    }
  };

  const theme = read('karaoke.theme');
  const light = theme ? theme === 'light' : matchMedia('(prefers-color-scheme: light)').matches;
  root.dataset.theme = light ? 'light' : 'dark';

  // Beside the search on a wide screen, tucked away on a narrow one (the width in remote.css).
  const wide = matchMedia('(min-width: 48rem)').matches;
  root.dataset.queue = wide && read('karaoke.queue') !== 'closed' ? 'open' : 'closed';
})();
