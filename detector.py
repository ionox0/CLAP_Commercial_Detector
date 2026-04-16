"""
CLAP Commercial Detector — core detection engine.

Can be used as a library (by app.py) or as a CLI:
    python detector.py --content "NFL football game with play-by-play commentary"
    python detector.py --content "CNN news broadcast" --window 3 --device 1
    python detector.py --list-devices
"""

import argparse
import sys
import time
from collections import deque
from threading import Event

import numpy as np
import sounddevice as sd
import torch
from transformers import ClapModel, ClapProcessor

SAMPLE_RATE = 48_000
MODEL_ID = "laion/clap-htsat-unfused"
DEFAULT_COMMERCIAL_PROMPT = "television commercial advertisement with music and voiceover"


def _is_model_cached() -> bool:
    try:
        from huggingface_hub import try_to_load_from_cache
        return try_to_load_from_cache(MODEL_ID, "config.json") is not None
    except Exception:
        return False


def load_model():
    if not _is_model_cached():
        print(f"First run: downloading {MODEL_ID} (~400 MB) …", flush=True)
    else:
        print(f"Loading {MODEL_ID} …", flush=True)
    model = ClapModel.from_pretrained(MODEL_ID)
    processor = ClapProcessor.from_pretrained(MODEL_ID)
    model.eval()
    if torch.cuda.is_available():
        model = model.cuda()
        print("Using CUDA")
    elif torch.backends.mps.is_available():
        model = model.to("mps")
        print("Using MPS (Apple Silicon)")
    else:
        print("Using CPU")
    return model, processor


def classify(audio: np.ndarray, model, processor, labels: list[str]) -> dict[str, float]:
    """Return {label: probability} for a mono float32 audio chunk."""
    inputs = processor(
        text=labels,
        audio=audio,
        return_tensors="pt",
        padding=True,
        sampling_rate=SAMPLE_RATE,
    )
    device = next(model.parameters()).device
    inputs = {k: v.to(device) if hasattr(v, "to") else v for k, v in inputs.items()}
    with torch.no_grad():
        outputs = model(**inputs)
    probs = outputs.logits_per_audio.softmax(dim=-1).squeeze().cpu().tolist()
    return dict(zip(labels, probs))


def run(
    commercial_prompt: str,
    content_prompt: str,
    window_secs: int = 5,
    device_index=None,
    on_result=None,   # callback(is_commercial: bool, scores: dict, confidence: float)
    stop_event: Event | None = None,
):
    """
    Run detection loop. Calls on_result() after each window.
    Stops when stop_event is set (or KeyboardInterrupt if running as CLI).
    """
    model, processor = load_model()
    labels = [commercial_prompt, content_prompt]
    num_samples = window_secs * SAMPLE_RATE
    buffer: deque[float] = deque(maxlen=num_samples)

    def audio_callback(indata, frames, time_info, status):
        if status:
            print(f"[sounddevice] {status}", file=sys.stderr)
        buffer.extend(indata[:, 0].tolist())

    stream = sd.InputStream(
        samplerate=SAMPLE_RATE,
        channels=1,
        dtype="float32",
        device=device_index,
        callback=audio_callback,
        blocksize=1024,
    )

    last_classify_time = time.monotonic()

    with stream:
        while not (stop_event and stop_event.is_set()):
            now = time.monotonic()
            if now - last_classify_time >= window_secs and len(buffer) >= num_samples:
                chunk = np.array(list(buffer), dtype=np.float32)
                scores = classify(chunk, model, processor, labels)
                commercial_score = scores[commercial_prompt]
                is_commercial = commercial_score > 0.5

                if on_result:
                    on_result(is_commercial, scores, commercial_score)
                else:
                    # CLI fallback output
                    print(f"[{time.strftime('%H:%M:%S')}]")
                    for label, prob in sorted(scores.items(), key=lambda x: -x[1]):
                        bar = "█" * int(prob * 30)
                        tag = "  ← COMMERCIAL" if label == commercial_prompt and is_commercial else ""
                        print(f"  {prob:5.1%}  {bar:<30}  {label[:60]}{tag}")
                    print()

                last_classify_time = now
            else:
                time.sleep(0.05)


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="CLAP Commercial Detector")
    parser.add_argument("--content", required=True, help="Text description of the TV content (e.g. 'NFL football game with crowd noise')")
    parser.add_argument("--commercial", default=DEFAULT_COMMERCIAL_PROMPT)
    parser.add_argument("--window", type=int, default=5)
    parser.add_argument("--device", type=int, default=None)
    parser.add_argument("--list-devices", action="store_true")
    args = parser.parse_args()

    if args.list_devices:
        print(sd.query_devices())
        return

    try:
        run(args.commercial, args.content, args.window, args.device)
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
