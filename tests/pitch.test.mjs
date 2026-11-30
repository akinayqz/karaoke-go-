// Numeric checks for the key changer. Run: node tests/pitch.test.mjs
import assert from 'node:assert';
import { readFileSync } from 'node:fs';

// pitch.js is a browser module; loading its text this way works on any Node.
const source = readFileSync(new URL('../karaoke/web/js/pitch.js', import.meta.url));
const { PitchShifter, BLOCK } = await import(`data:text/javascript;base64,${source.toString('base64')}`);

function run(fs, semitones, seconds, gen) {
  const dsp = new PitchShifter(fs);
  dsp.setSemitones(semitones);
  const blocks = Math.floor((fs * seconds) / BLOCK);
  const L = new Float32Array(blocks * BLOCK);
  const R = new Float32Array(blocks * BLOCK);
  const inL = new Float32Array(BLOCK);
  const inR = new Float32Array(BLOCK);
  for (let b = 0; b < blocks; b++) {
    for (let i = 0; i < BLOCK; i++) [inL[i], inR[i]] = gen(b * BLOCK + i);
    dsp.process(inL, inR, L.subarray(b * BLOCK, (b + 1) * BLOCK), R.subarray(b * BLOCK, (b + 1) * BLOCK), BLOCK);
  }
  return { L, R, latency: dsp.latency };
}

// Frequency from positive-going zero crossings, with sub-sample interpolation.
function frequency(x, fs, from, to) {
  let first = -1;
  let last = -1;
  let count = 0;
  for (let i = from + 1; i < to; i++) {
    if (x[i - 1] < 0 && x[i] >= 0) {
      const t = i - 1 + -x[i - 1] / (x[i] - x[i - 1]);
      if (first < 0) first = t;
      else count++;
      last = t;
    }
  }
  return (count * fs) / (last - first);
}

function rms(x, from, to) {
  let s = 0;
  for (let i = from; i < to; i++) s += x[i] * x[i];
  return Math.sqrt(s / (to - from));
}

const cents = (a, b) => 1200 * Math.log2(a / b);

for (const fs of [44100, 48000]) {
  const sine = (f) => (i) => 0.5 * Math.sin((2 * Math.PI * f * i) / fs);
  let worstCents = 0;
  let worstDip = Infinity;

  for (let st = -6; st <= 6; st++) {
    const ratio = Math.pow(2, st / 12);
    const tone = sine(220);
    const { L, latency } = run(fs, st, 4, (i) => [tone(i), tone(i)]);
    const from = Math.ceil(latency) + fs / 2;
    const to = L.length;

    const err = cents(frequency(L, fs, from, to), 220 * ratio);
    worstCents = Math.max(worstCents, Math.abs(err));
    assert(Math.abs(err) < 1, `pitch off at ${st} st: ${err.toFixed(2)} cents`);

    // Unrelated tones left and right stay on their own sides and in tune.
    // (Splices can't align both at once, so the tolerance is looser.)
    const other = sine(554.37);
    const wide = run(fs, st, 4, (i) => [tone(i), other(i)]);
    const errL = cents(frequency(wide.L, fs, from, to), 220 * ratio);
    const errR = cents(frequency(wide.R, fs, from, to), 554.37 * ratio);
    assert(Math.abs(errL) < 12 && Math.abs(errR) < 12, `stereo pitch off at ${st} st: ${errL.toFixed(2)} / ${errR.toFixed(2)} cents`);

    // Level holds steady with no dropouts once running.
    const win = Math.round(fs * 0.02);
    for (let i = from; i + win < to; i += win) {
      const level = rms(L, i, i + win) / (0.5 / Math.SQRT2);
      worstDip = Math.min(worstDip, level);
      assert(level > 0.7 && level < 1.3, `level ${level.toFixed(2)} at ${st} st, t=${(i / fs).toFixed(2)}s`);
    }
  }

  // A key change fades the block it lands on to silence and restarts cleanly.
  const changing = new PitchShifter(fs);
  const block = new Float32Array(BLOCK).fill(0.5);
  const out = [new Float32Array(BLOCK), new Float32Array(BLOCK)];
  for (let i = 0; i < 2; i++) changing.process(block, block, out[0], out[1], BLOCK); // the very first block fades in
  changing.retune(4, out[0], out[1], BLOCK);
  assert(changing.semitones === 4 && out[0][BLOCK - 1] === 0 && out[1][BLOCK - 1] === 0 && out[0][0] > 0.49, 'key change did not fade out');

  // Passthrough at 0 is exact.
  const { L: dry } = run(fs, 0, 0.5, (i) => [sine(440)(i), sine(440)(i)]);
  for (let i = BLOCK; i < dry.length; i++) assert(Math.abs(dry[i] - sine(440)(i)) < 1e-6, 'passthrough altered the signal');

  // Reported latency matches the measured delay of a rhythmic envelope.
  let worstLatency = 0;
  const hop = Math.round(fs / 1000);
  const envelope = (x) => {
    const e = new Float32Array(Math.floor(x.length / hop));
    for (let i = 0; i < e.length; i++) e[i] = rms(x, i * hop, (i + 1) * hop);
    return e;
  };
  let seed = 7;
  const rand = () => ((seed = (seed * 1103515245 + 12345) & 0x7fffffff) / 0x7fffffff);
  const gates = Array.from({ length: 80 }, () => (rand() > 0.5 ? 1 : 0));
  const beat = (i) => {
    const g = gates[Math.floor(i / (fs * 0.11)) % gates.length];
    const v = g * 0.5 * Math.sin((2 * Math.PI * 330 * i) / fs);
    return [v, v];
  };
  const dryEnv = envelope(Float32Array.from({ length: fs * 8 }, (_, i) => beat(i)[0]));
  for (const st of [-6, -3, -1, 1, 3, 6]) {
    const { L, latency } = run(fs, st, 8, beat);
    const wetEnv = envelope(L);
    let bestLag = 0;
    let bestScore = -Infinity;
    for (let lag = 0; lag < 400; lag++) {
      let s = 0;
      for (let i = 500; i + lag < wetEnv.length; i++) s += dryEnv[i] * wetEnv[i + lag];
      if (s > bestScore) [bestScore, bestLag] = [s, lag];
    }
    const err = bestLag - (latency / fs) * 1000;
    worstLatency = Math.max(worstLatency, Math.abs(err));
    assert(Math.abs(err) < 15, `latency off by ${err.toFixed(1)} ms at ${st} st`);
  }

  // Real-time budget: one second of stereo audio must take far less than a second.
  const noise = () => [Math.random() - 0.5, Math.random() - 0.5];
  const t0 = process.hrtime.bigint();
  run(fs, 3, 10, noise);
  const load = Number(process.hrtime.bigint() - t0) / 1e9 / 10;
  assert(load < 0.25, `too slow: ${(load * 100).toFixed(1)}% of real time`);

  console.log(
    `${fs} Hz  pitch within ${worstCents.toFixed(2)} cents  level ≥ ${worstDip.toFixed(2)}  latency within ${worstLatency.toFixed(1)} ms  cpu ${(load * 100).toFixed(1)}%`
  );
}
console.log('ok');
