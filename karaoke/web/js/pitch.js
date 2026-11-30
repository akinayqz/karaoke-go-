// Real-time key change: WSOLA time-stretch followed by resampling, so pitch
// moves while tempo stays put. Stereo is processed with shared offsets to keep
// the image intact. At 0 semitones audio passes through untouched.
//
// This file is only the arithmetic. pitch-worklet.js runs it on the browser's
// audio thread; engine.js runs it on the page where that is not allowed.
//
// The stretcher overlap-adds short windows (32 ms, half overlapping). Before
// each one is laid down it is slid by up to ±12 ms to wherever it best
// continues the sound already written, which keeps notes smooth and drum hits
// single. Sizes were tuned by round-trip tests on music against ffmpeg's
// atempo and rubberband filters.

export const BLOCK = 128; // frames per call to process()
const HOLD_BLOCKS = 4;
const HOP_SECONDS = 0.016;
const SEEK_SECONDS = 0.024;
const COARSE = 4; // the first search pass runs on mono audio averaged in groups of 4
const CANDIDATES = 3;

export class PitchShifter {
  constructor(sampleRate) {
    this.fs = sampleRate;
    const hop = (this.hop = Math.round(sampleRate * HOP_SECONDS));
    this.seek = Math.round((sampleRate * SEEK_SECONDS) / COARSE) * COARSE;
    this.input = new Float32Array(2 * Math.ceil(sampleRate * 0.5));
    this.mid = new Float32Array(2 * Math.max(65536, Math.ceil(sampleRate)));
    this.tail = new Float32Array(2 * hop);
    this.rise = new Float32Array(hop);
    for (let i = 0; i < hop; i++) this.rise[i] = 0.5 - 0.5 * Math.cos((Math.PI * (i + 0.5)) / hop);
    this.coarseInput = new Float32Array(Math.ceil((this.seek + hop) / COARSE));
    this.coarseTail = new Float32Array(Math.ceil(hop / COARSE));
    this.scores = new Float32Array(this.seek / COARSE);
    this.setSemitones(0);
  }

  setSemitones(semitones) {
    this.semitones = semitones;
    this.bypass = semitones === 0;
    this.rate = Math.pow(2, semitones / 12);
    const tempo = 1 / this.rate;
    const { hop, seek } = this;
    this.skip = tempo * hop;
    this.need = Math.max(Math.round(this.skip) + hop, 2 * hop) + seek;
    // Average delay through the stretcher, in frames. Within a window the
    // delay drifts by (tempo - 1) * length, hence the last term.
    this.latency = this.bypass ? 0 : this.need - seek / 2 + (HOLD_BLOCKS - 0.5) * BLOCK + (hop * (tempo - 1)) / 2;

    this.inputLen = 0;
    this.skipFract = 0;
    this.tail.fill(0);
    // One silent frame of history for the interpolator.
    this.mid[0] = this.mid[1] = 0;
    this.midLen = 1;
    this.midPos = 1;
    this.frac = 0;
    this.primed = false;
    this.hold = HOLD_BLOCKS;
    this.fadeIn = true;
  }

  process(inL, inR, outL, outR, n) {
    if (this.bypass) {
      if (inL) {
        outL.set(inL);
        outR.set(inR || inL);
      } else {
        outL.fill(0);
        outR.fill(0);
      }
    } else {
      this.push(inL, inR, n);
      while (this.inputLen >= this.need) this.step();
      if (!this.pull(outL, outR, n)) return;
    }
    if (this.fadeIn) {
      this.fadeIn = false;
      for (let i = 0; i < n; i++) {
        const g = i / n;
        outL[i] *= g;
        outR[i] *= g;
      }
    }
  }

  // Change key after a block has been written: fade that block out, then
  // start cleanly in the new key.
  retune(semitones, outL, outR, n) {
    for (let i = 0; i < n; i++) {
      const g = 1 - (i + 1) / n;
      outL[i] *= g;
      if (outR !== outL) outR[i] *= g;
    }
    this.setSemitones(semitones);
  }

  push(inL, inR, n) {
    const buf = this.input;
    let w = this.inputLen * 2;
    if (inL) {
      const r = inR || inL;
      for (let i = 0; i < n; i++) {
        buf[w++] = inL[i];
        buf[w++] = r[i];
      }
    } else {
      buf.fill(0, w, w + 2 * n);
    }
    this.inputLen += n;
  }

  // Lay down one half-window: fade out what followed the previous window in
  // the input (the tail) while fading in the best-matching spot of new input.
  step() {
    const { hop, input, tail, rise } = this;
    if ((this.midLen + hop) * 2 > this.mid.length) this.compact();
    const mid = this.mid;

    const base = this.bestOffset() * 2;
    let w = this.midLen * 2;
    for (let i = 0; i < hop; i++) {
      const f = rise[i];
      const j = i * 2;
      mid[w++] = tail[j] * (1 - f) + input[base + j] * f;
      mid[w++] = tail[j + 1] * (1 - f) + input[base + j + 1] * f;
    }
    this.midLen += hop;
    tail.set(input.subarray(base + 2 * hop, base + 4 * hop));

    this.skipFract += this.skip;
    const advance = Math.floor(this.skipFract);
    this.skipFract -= advance;
    input.copyWithin(0, advance * 2, this.inputLen * 2);
    this.inputLen -= advance;
  }

  // Where in the next `seek` frames does the input best continue the tail?
  // A cheap pass on low-passed mono audio proposes candidates; the best of
  // them are then compared sample by sample.
  bestOffset() {
    const { input, tail, seek, hop, scores } = this;
    const low = this.coarseInput;
    const lowTail = this.coarseTail;
    const width = COARSE * 2;
    for (let g = 0; g < low.length; g++) {
      let sum = 0;
      for (let j = g * width, end = j + width; j < end; j++) sum += input[j];
      low[g] = sum;
    }
    const m = Math.floor(hop / COARSE);
    for (let g = 0; g < m; g++) {
      let sum = 0;
      for (let j = g * width, end = j + width; j < end; j++) sum += tail[j];
      lowTail[g] = sum;
    }

    const lags = scores.length;
    for (let i = 0; i < lags; i++) {
      let corr = 0;
      let norm = 0;
      for (let g = 0; g < m; g++) {
        const v = low[i + g];
        corr += lowTail[g] * v;
        norm += v * v;
      }
      scores[i] = this.weigh(corr, norm, i / lags);
    }

    let best = -Infinity;
    let bestAt = 0;
    for (let pick = 0; pick < CANDIDATES; pick++) {
      let top = -Infinity;
      let at = -1;
      for (let i = 0; i < lags; i++) {
        if (scores[i] > top) {
          top = scores[i];
          at = i;
        }
      }
      if (at < 0) break;
      for (let i = Math.max(0, at - 2); i <= Math.min(lags - 1, at + 2); i++) scores[i] = -Infinity;

      const centre = at * COARSE;
      const to = Math.min(seek - 1, centre + COARSE);
      for (let i = Math.max(0, centre - COARSE); i <= to; i++) {
        let corr = 0;
        let norm = 0;
        for (let j = 0, b = i * 2, len = hop * 2; j < len; j++) {
          const v = input[b + j];
          corr += tail[j] * v;
          norm += v * v;
        }
        const score = this.weigh(corr, norm, i / seek);
        if (score > best) {
          best = score;
          bestAt = i;
        }
      }
    }
    return bestAt;
  }

  // Normalised correlation, leaning slightly towards the middle of the range.
  weigh(corr, norm, where) {
    const t = 2 * where - 1;
    return (corr / Math.sqrt(norm < 1e-9 ? 1 : norm) + 0.1) * (1 - 0.25 * t * t);
  }

  // Resample the stretched signal by `rate` (4-point Hermite interpolation).
  pull(outL, outR, n) {
    const rate = this.rate;
    const mid = this.mid;
    const available = this.midLen - this.midPos;
    const reach = Math.floor(this.frac + (n - 1) * rate) + 2;
    if (!this.primed && available > reach && this.hold-- <= 0) this.primed = true;
    if (!this.primed || available <= reach) {
      if (this.primed) {
        this.primed = false;
        this.hold = HOLD_BLOCKS;
        this.fadeIn = true;
      }
      outL.fill(0);
      outR.fill(0);
      return false;
    }

    let pos = this.frac;
    const origin = this.midPos;
    for (let i = 0; i < n; i++) {
      const k = Math.floor(pos);
      const x = pos - k;
      const j = (origin + k) * 2;
      outL[i] = hermite(mid[j - 2], mid[j], mid[j + 2], mid[j + 4], x);
      outR[i] = hermite(mid[j - 1], mid[j + 1], mid[j + 3], mid[j + 5], x);
      pos += rate;
    }
    const advance = Math.floor(pos);
    this.frac = pos - advance;
    this.midPos += advance;
    if (this.midPos > 16384) this.compact();
    return true;
  }

  compact() {
    const from = Math.max(0, this.midPos - 1);
    this.mid.copyWithin(0, from * 2, this.midLen * 2);
    this.midLen -= from;
    this.midPos -= from;
  }
}

function hermite(ym1, y0, y1, y2, x) {
  const c1 = 0.5 * (y1 - ym1);
  const c2 = ym1 - 2.5 * y0 + 2 * y1 - 0.5 * y2;
  const c3 = 0.5 * (y2 - ym1) + 1.5 * (y0 - y1);
  return ((c3 * x + c2) * x + c1) * x + y0;
}
