// Lyrics, two rows at a time as on a karaoke screen: the line being sung and
// the one after it. Lines take the rows in turn, so the next line is already
// in place while the current one is sung and nothing moves as you read. A line
// fills with colour as it is sung: word by word where the lyrics time each
// word, all at once where they only time the line.

const PAUSE = 6; // a gap this long between two lines clears the screen
const LINGER = 1.2; // how long the last line before a pause stays up
const LEAD = 5; // how early the first line after a pause appears
const COUNT = 3; // seconds counted in with dots

export class Lyrics {
  constructor(layer) {
    this.layer = layer;
    this.rows = [...layer.querySelectorAll('.line')];
    this.offset = 0; // seconds the lyrics are moved later
    this.lines = [];
    this.shown = [null, null]; // the line in each row
    this.spans = [[], []];
    window.addEventListener('resize', () => this.rows.forEach((row, index) => this.fit(row, this.shown[index])));
  }

  // lines: [start, end, text, words?], words: [[start, length, text], …], all in seconds.
  load(lines) {
    this.clear();
    let previous = null;
    this.lines = lines.map(([start, end, text, words]) => {
      const line = { start, end, text, words, opens: !previous || start - previous.end >= PAUSE, closes: true };
      line.row = line.opens ? 0 : 1 - previous.row;
      if (previous) previous.closes = line.opens;
      previous = line;
      return line;
    });
  }

  clear() {
    this.lines = [];
    this.rows.forEach((row, index) => this.write(index, null));
  }

  tick(position) {
    const time = position - this.offset;
    const lines = this.lines;
    let low = 0;
    let high = lines.length;
    while (low < high) {
      const middle = (low + high) >> 1;
      if (lines[middle].start <= time) low = middle + 1;
      else high = middle;
    }
    const line = lines[low - 1]; // the last line to have started
    const coming = lines[low];

    const want = [null, null];
    let count = 0;
    if (line && (!line.closes || time < line.end + LINGER)) {
      want[line.row] = line;
      if (!line.closes) want[1 - line.row] = coming;
    } else if (coming && time >= coming.start - LEAD) {
      want[coming.row] = coming;
      if (!coming.closes) want[1 - coming.row] = lines[low + 1];
      count = Math.min(COUNT, Math.ceil(coming.start - time));
    }

    this.rows.forEach((row, index) => {
      const wanted = want[index] || null;
      if (wanted !== this.shown[index]) this.write(index, wanted);
      if (!wanted) return;
      const sung = wanted === line;
      row.classList.toggle('is-sung', sung);
      this.fill(index, wanted, sung ? time : -Infinity); // after a jump back, a line may be waiting again
      const dots = wanted === coming && wanted.opens ? String(count) : '';
      if (row.dataset.count !== dots) row.dataset.count = dots;
    });
  }

  write(index, line) {
    const row = this.rows[index];
    this.shown[index] = line;
    row.classList.toggle('is-shown', Boolean(line));
    if (!line) return; // the old words stay while the row fades out
    row.classList.remove('is-sung');
    row.dataset.count = '';
    this.spans[index] = (line.words || [[line.start, 0, line.text]]).map(([, , text]) => {
      const span = document.createElement('span');
      span.textContent = text;
      return span;
    });
    row.classList.toggle('is-whole', !line.words);
    row.replaceChildren(...this.spans[index]);
    this.fit(row, line);
  }

  // A line too long for the screen is set smaller rather than cut off.
  fit(row, line) {
    row.style.fontSize = '';
    let size = 1;
    // Type does not shrink in exact proportion, so measure again after each try.
    for (let attempt = 0; line && attempt < 3 && row.scrollWidth > row.clientWidth && size > 0.4; attempt++) {
      size = Math.max(0.4, (size * row.clientWidth * 0.99) / row.scrollWidth);
      row.style.fontSize = `${size * 100}%`;
    }
  }

  fill(index, line, time) {
    const spans = this.spans[index];
    if (!line.words) return setFill(spans[0], Number(time >= line.start));
    line.words.forEach(([start, length], word) => {
      setFill(spans[word], length > 0 ? Math.max(0, Math.min(1, (time - start) / length)) : Number(time >= start));
    });
  }
}

function setFill(span, fraction) {
  const value = `${Math.round(fraction * 1000) / 10}%`;
  if ((span.dataset.fill || '0%') !== value) {
    span.dataset.fill = value;
    span.style.setProperty('--fill', value);
  }
}
