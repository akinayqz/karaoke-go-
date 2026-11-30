"""Split a song into vocals and instrumental with Demucs.

Runs as its own process so the model's memory is released after every song:

    python stems.py <audio file> <output folder>

Progress is reported on stdout as JSON lines: {"progress": 0.42}
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")

MODEL = os.environ.get("KARAOKE_MODEL", "htdemucs")
BITRATE = "256k"


def report(progress: float) -> None:
    print(json.dumps({"progress": round(min(1.0, max(0.0, progress)), 3)}), flush=True)


def read_audio(path: Path, samplerate: int):
    import numpy as np
    import torch

    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a:0", "-f", "f32le", "-ac", "2", "-ar", str(samplerate), "-"],
        capture_output=True,
        check=True,
    ).stdout
    samples = np.frombuffer(raw, dtype=np.float32).copy()
    return torch.from_numpy(samples).reshape(-1, 2).t().contiguous()


def write_audio(wav, path: Path, samplerate: int) -> None:
    tmp = path.with_name(f".{path.stem}.tmp.m4a")
    pcm = wav.clamp(-1, 1).t().contiguous().numpy().tobytes()
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(samplerate), "-ac", "2", "-i", "-",
         "-c:a", "aac", "-b:a", BITRATE, "-movflags", "+faststart", "-f", "mp4", str(tmp)],
        input=pcm,
        check=True,
    )
    tmp.replace(path)


def devices() -> list[str]:
    import torch

    found = []
    if torch.backends.mps.is_available():
        found.append("mps")
    if torch.cuda.is_available():
        found.append("cuda")
    return found + ["cpu"]


def main(source: str, out: str) -> None:
    import torch
    from demucs.api import Separator

    src, folder = Path(source), Path(out)
    stems = None
    for device in devices():
        try:
            def on_chunk(info: dict) -> None:
                length = info.get("audio_length") or 0
                if length and info.get("state") == "end":
                    report(0.02 + 0.96 * (info.get("segment_offset", 0) / length))

            separator = Separator(model=MODEL, device=device, callback=on_chunk)
            mix = read_audio(src, separator.samplerate)
            report(0.02)
            with torch.no_grad():
                _, stems = separator.separate_tensor(mix)
            break
        except Exception as error:  # fall back to the next device
            print(f"{device}: {error}", file=sys.stderr, flush=True)
            if device == "cpu":
                raise

    vocals = stems["vocals"].cpu()
    # Everything that is not the voice, so the two files add back up to the original.
    outputs = [(mix - vocals, folder / "instrumental.m4a"), (vocals, folder / "vocals.m4a")]
    with ThreadPoolExecutor(2) as pool:
        for result in [pool.submit(write_audio, wav, path, separator.samplerate) for wav, path in outputs]:
            result.result()
    report(1.0)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
