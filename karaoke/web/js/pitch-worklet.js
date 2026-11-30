// The key changer on the browser's audio thread. Browsers only allow this on
// localhost or https; anywhere else engine.js runs the same PitchShifter itself.

import { PitchShifter } from './pitch.js';

class PitchShifterProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.dsp = new PitchShifter(sampleRate);
    this.target = 0;
    this.port.onmessage = (e) => {
      const st = Number(e.data && e.data.semitones);
      if (Number.isFinite(st)) this.target = Math.min(12, Math.max(-12, Math.round(st)));
    };
  }

  process(inputs, outputs) {
    const input = inputs[0] || [];
    const outL = outputs[0][0];
    const outR = outputs[0][1] || outL;
    const n = outL.length;
    this.dsp.process(input[0], input[1], outL, outR, n);

    if (this.target !== this.dsp.semitones) {
      this.dsp.retune(this.target, outL, outR, n);
      this.port.postMessage({ latency: this.dsp.latency / sampleRate });
    }
    return true;
  }
}

registerProcessor('pitch-shifter', PitchShifterProcessor);
