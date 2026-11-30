// Bullet comments: each flies right to left across the top of the picture at
// the moment in the song its writer posted it. Timing follows the playback
// position, so pausing freezes them and seeking starts them afresh.

const FLIGHT = 9; // seconds to cross the screen
const GAP = 0.8; // clear space kept between two comments in a lane, in ems
const LATE = 1; // a comment missed by more than this many seconds is skipped

export class Bullets {
  constructor(layer) {
    this.layer = layer;
    this.items = []; // [seconds, colour, text], in time order
    this.next = 0;
    this.position = 0;
    this.lanes = [];
    this.metrics = null;
    this.pen = document.createElement('canvas').getContext('2d');
    window.addEventListener('resize', () => {
      this.metrics = null;
    });
  }

  load(items) {
    this.items = items;
    this.rewind(this.position);
  }

  clear() {
    this.items = [];
    this.wipe();
  }

  wipe() {
    this.layer.replaceChildren();
    this.lanes = [];
  }

  rewind(position) {
    this.wipe();
    let low = 0;
    let high = this.items.length;
    while (low < high) {
      const middle = (low + high) >> 1;
      if (this.items[middle][0] < position) low = middle + 1;
      else high = middle;
    }
    this.next = low;
    this.position = position;
  }

  tick(position, playing) {
    this.layer.classList.toggle('is-paused', !playing);
    if (position < this.position - 0.5 || position > this.position + 2) this.rewind(position);
    this.position = position;
    if (!playing) return;
    while (this.next < this.items.length && this.items[this.next][0] <= position) {
      const item = this.items[this.next++];
      if (position - item[0] <= LATE) this.launch(item, position);
    }
  }

  measure() {
    const style = getComputedStyle(this.layer);
    const size = parseFloat(style.fontSize);
    const laneHeight = size * 1.5;
    this.pen.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
    this.metrics = {
      size,
      laneHeight,
      width: this.layer.clientWidth,
      lanes: Math.max(1, Math.floor(this.layer.clientHeight / laneHeight)),
    };
    return this.metrics;
  }

  // Put the comment in the first lane where it will not touch the one ahead.
  // When every lane is busy it is dropped rather than drawn on top of another.
  launch([, colour, text], now) {
    const { size, laneHeight, width, lanes } = this.metrics || this.measure();
    const length = this.pen.measureText(text).width;
    const speed = (width + length) / FLIGHT;
    for (let lane = 0; lane < lanes; lane++) {
      const ahead = this.lanes[lane];
      if (ahead) {
        const since = now - ahead.start;
        const entered = ((width + ahead.length) / FLIGHT) * since;
        if (entered < ahead.length + GAP * size) continue; // still coming in
        if (width / speed < FLIGHT - since) continue; // would catch up with it
      }
      this.lanes[lane] = { start: now, length };

      const bullet = document.createElement('span');
      bullet.textContent = text;
      bullet.style.top = `${lane * laneHeight}px`;
      bullet.style.color = colour;
      bullet.style.animationDuration = `${FLIGHT}s`;
      if (isDark(colour)) bullet.classList.add('is-dark');
      bullet.addEventListener('animationend', () => bullet.remove(), { once: true });
      this.layer.append(bullet);
      return;
    }
  }
}

function isDark(colour) {
  const value = parseInt(colour.slice(1), 16);
  const [r, g, b] = [value >> 16, (value >> 8) & 255, value & 255];
  return 0.2126 * r + 0.7152 * g + 0.0722 * b < 70;
}
