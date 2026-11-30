// The audio side of the display. Songs are decoded in full and played from
// memory, which keeps vocals and instrumental sample-locked and lets the
// video follow the audio clock.
//
//   stems:  instrumental ─────────────┐
//           vocals ──► fader ─────────┤
//   mix:    original ─► centre cut ───┴─► fade ─► key change ─► master ─► out

import { PitchShifter, BLOCK } from './pitch.js';

const RAMP = 0.02;
const BASS_CUTOFF = 120; // Hz kept in the centre when vocals are cut without stems
const KERNEL_TAPS = 4095;
const PAGE_FRAMES = 2048; // buffer of the key changer when it has to run on the page

// Windowed-sinc low-pass (Blackman), unity gain at DC.
function lowpassKernel(ctx, cutoff, taps) {
  const buffer = ctx.createBuffer(1, taps, ctx.sampleRate);
  const h = buffer.getChannelData(0);
  const centre = (taps - 1) / 2;
  const width = (2 * cutoff) / ctx.sampleRate;
  let sum = 0;
  for (let n = 0; n < taps; n++) {
    const x = n - centre;
    const phase = (2 * Math.PI * n) / (taps - 1);
    const window = 0.42 - 0.5 * Math.cos(phase) + 0.08 * Math.cos(2 * phase);
    h[n] = (x === 0 ? width : Math.sin(Math.PI * width * x) / (Math.PI * x)) * window;
    sum += h[n];
  }
  for (let n = 0; n < taps; n++) h[n] /= sum;
  return buffer;
}

// Cutting the centre only makes sense if left and right actually differ.
function hasStereoWidth(buffer) {
  if (buffer.numberOfChannels < 2) return false;
  const left = buffer.getChannelData(0);
  const right = buffer.getChannelData(1);
  let mid = 0;
  let side = 0;
  for (let i = 0; i < left.length; i += 7) {
    mid += (left[i] + right[i]) ** 2;
    side += (left[i] - right[i]) ** 2;
  }
  return side > mid * 0.001;
}

export class Engine {
  constructor() {
    this.ctx = null;
    this.buffers = null;
    this.mode = null; // 'stems' | 'mix'
    this.duration = 0;
    this.offset = 0;
    this.startedAt = 0;
    this.playing = false;
    this.sources = [];
    this.run = 0;
    this.key = 0;
    this.vocal = 1;
    this.wide = false;
    this.shiftLatency = 0;
    this.onended = null;
  }

  async init() {
    const ctx = (this.ctx = new AudioContext({ latencyHint: 'playback' }));

    this.master = this._gain(1);
    this.master.connect(ctx.destination);

    this.shifter = await this._keyChanger();
    this.shifter.connect(this.master);

    this.fade = this._gain(1);
    this.fade.connect(this.shifter);

    // With stems, the vocal level is simply a fader.
    this.instIn = this._gain(1);
    this.vocalIn = this._gain(1);
    this.instIn.connect(this.fade);
    this.vocalIn.connect(this.fade);

    // Until stems exist: a voice sits in the centre of a mix, so the vocal
    // level turns down what left and right share (mid) and leaves alone what
    // differs (side). The bass sits in the centre too, so the lows stay.
    //   left = mid + side, right = mid − side
    this.mixIn = this._gain(1, 2);
    const split = ctx.createChannelSplitter(2);
    const join = ctx.createChannelMerger(2);
    const mid = this._gain(0.5, 1);
    const side = this._gain(0.5, 1);
    const negative = this._gain(-1, 1);
    this.mixIn.connect(split);
    split.connect(mid, 0);
    split.connect(mid, 1);
    split.connect(side, 0);
    split.connect(negative, 1);
    negative.connect(side);

    // A linear-phase low-pass picks out the lows; everything else is delayed
    // by the same amount so the parts line up again when summed.
    const lowpass = ctx.createConvolver();
    lowpass.normalize = false;
    lowpass.channelCount = 1;
    lowpass.channelCountMode = 'explicit';
    lowpass.buffer = lowpassKernel(ctx, BASS_CUTOFF, KERNEL_TAPS);
    this.mixDelay = (KERNEL_TAPS - 1) / 2 / ctx.sampleRate;
    const align = () => {
      const delay = ctx.createDelay(1);
      delay.channelCount = 1;
      delay.channelCountMode = 'explicit';
      delay.delayTime.value = this.mixDelay;
      return delay;
    };

    this.midLevel = this._gain(1, 1);
    this.midLows = this._gain(0, 1);
    mid.connect(align()).connect(this.midLevel);
    mid.connect(lowpass).connect(this.midLows);
    const plusSide = side.connect(align());
    const minusSide = plusSide.connect(this._gain(-1, 1));
    for (const part of [this.midLevel, this.midLows, plusSide]) part.connect(join, 0, 0);
    for (const part of [this.midLevel, this.midLows, minusSide]) part.connect(join, 0, 1);
    join.connect(this.fade);
  }

  // The key changer belongs on the audio thread, but browsers only allow that
  // on localhost or https. A display opened by its network address runs the
  // same code here on the page instead, a buffer at a time.
  async _keyChanger() {
    const ctx = this.ctx;
    try {
      await ctx.audioWorklet.addModule('/static/js/pitch-worklet.js');
      const node = new AudioWorkletNode(ctx, 'pitch-shifter', {
        numberOfInputs: 1,
        numberOfOutputs: 1,
        outputChannelCount: [2],
        channelCount: 2,
        channelCountMode: 'explicit',
      });
      node.port.onmessage = (event) => {
        this.shiftLatency = event.data.latency || 0;
      };
      this._retune = (semitones) => node.port.postMessage({ semitones });
      return node;
    } catch {
      const node = ctx.createScriptProcessor(PAGE_FRAMES, 2, 2);
      const dsp = new PitchShifter(ctx.sampleRate);
      // Measured in Chrome and Safari: sound leaves this kind of node two buffers late.
      const buffered = (2 * PAGE_FRAMES) / ctx.sampleRate;
      let target = 0;
      this.shiftLatency = buffered;
      node.onaudioprocess = ({ inputBuffer, outputBuffer }) => {
        const inL = inputBuffer.getChannelData(0);
        const inR = inputBuffer.getChannelData(1);
        const outL = outputBuffer.getChannelData(0);
        const outR = outputBuffer.getChannelData(1);
        for (let from = 0; from < PAGE_FRAMES; from += BLOCK) {
          const to = from + BLOCK;
          const left = outL.subarray(from, to);
          const right = outR.subarray(from, to);
          dsp.process(inL.subarray(from, to), inR.subarray(from, to), left, right, BLOCK);
          if (target !== dsp.semitones) {
            dsp.retune(target, left, right, BLOCK);
            this.shiftLatency = buffered + dsp.latency / ctx.sampleRate;
          }
        }
      };
      this._retune = (semitones) => {
        target = semitones;
      };
      return node;
    }
  }

  _gain(value, channels) {
    const node = this.ctx.createGain();
    node.gain.value = value;
    if (channels) {
      node.channelCount = channels;
      node.channelCountMode = 'explicit';
    }
    return node;
  }

  // Seconds between a sample being scheduled and being heard.
  get latency() {
    const output = this.ctx.outputLatency || this.ctx.baseLatency || 0;
    return output + this.shiftLatency + (this.mode === 'mix' ? this.mixDelay : 0);
  }

  get position() {
    if (!this.playing) return this.offset;
    return Math.min(this.duration, this.offset + Math.max(0, this.ctx.currentTime - this.startedAt));
  }

  async decode(urls) {
    const entries = await Promise.all(
      Object.entries(urls).map(async ([name, url]) => {
        const response = await fetch(url);
        if (!response.ok) throw new Error(`${url}: ${response.status}`);
        return [name, await this.ctx.decodeAudioData(await response.arrayBuffer())];
      })
    );
    return Object.fromEntries(entries);
  }

  // Swap in new audio, keeping position and play state (used when stems arrive mid-song).
  use(buffers) {
    const position = this.position;
    const wasPlaying = this.playing;
    this._halt();
    this.buffers = buffers;
    this.mode = buffers.mix ? 'mix' : 'stems';
    this.wide = this.mode === 'mix' && hasStereoWidth(buffers.mix);
    this.duration = (buffers.mix || buffers.inst).duration;
    this._applyVocal();
    this.offset = Math.min(position, this.duration);
    if (wasPlaying) this._start();
  }

  reset() {
    this._halt();
    this.buffers = null;
    this.mode = null;
    this.duration = 0;
    this.offset = 0;
  }

  play() {
    if (!this.buffers || this.playing) return;
    if (this.offset >= this.duration - 0.05) this.offset = 0;
    this._start();
  }

  pause() {
    if (!this.playing) return;
    this.offset = this.position;
    this._halt();
  }

  seek(seconds) {
    const wasPlaying = this.playing;
    this._halt();
    this.offset = Math.max(0, Math.min(seconds, Math.max(0, this.duration - 0.05)));
    if (wasPlaying) this._start();
  }

  setKey(semitones) {
    if (semitones === this.key) return;
    this.key = semitones;
    this._retune(semitones);
  }

  setVocal(level) {
    if (level === this.vocal) return;
    this.vocal = level;
    this._applyVocal();
  }

  _applyVocal() {
    const now = this.ctx.currentTime;
    // A mono recording has no centre to cut; it plays untouched until stems arrive.
    const centre = this.wide ? this.vocal : 1;
    this.vocalIn.gain.setTargetAtTime(this.vocal, now, 0.03);
    this.midLevel.gain.setTargetAtTime(centre, now, 0.03);
    this.midLows.gain.setTargetAtTime(1 - centre, now, 0.03);
  }

  _start() {
    const ctx = this.ctx;
    const at = ctx.currentTime + 0.06;
    const run = ++this.run;
    const feeds =
      this.mode === 'stems'
        ? [[this.buffers.inst, this.instIn], [this.buffers.vocals, this.vocalIn]]
        : [[this.buffers.mix, this.mixIn]];

    this.sources = feeds.map(([buffer, into]) => {
      const source = ctx.createBufferSource();
      source.buffer = buffer;
      source.connect(into);
      source.start(at, this.offset);
      return source;
    });
    this.sources[0].onended = () => {
      if (run !== this.run) return;
      this.playing = false;
      this.offset = this.duration;
      this.sources = [];
      this.onended?.();
    };

    this.fade.gain.setValueAtTime(0, at);
    this.fade.gain.linearRampToValueAtTime(1, at + RAMP);
    this.startedAt = at;
    this.playing = true;
  }

  _halt() {
    if (!this.playing) return;
    this.run++;
    this.playing = false;
    const now = this.ctx.currentTime;
    const gain = this.fade.gain;
    gain.cancelScheduledValues(0);
    gain.setValueAtTime(gain.value, now);
    gain.linearRampToValueAtTime(0, now + RAMP);
    for (const source of this.sources) {
      source.onended = null;
      source.stop(now + RAMP + 0.005);
    }
    this.sources = [];
  }
}
