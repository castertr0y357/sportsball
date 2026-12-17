"""Extract training frames from recorded softball .mp4 games for YOLO labeling."""

from __future__ import annotations

import argparse
from pathlib import Path


def extract_frames(video_path: Path, out_dir: Path, target_fps: float = 2.0) -> int:
    """Save sampled frames from `video_path` into `out_dir` at `target_fps`."""
    import cv2

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"Cannot open video: {video_path}")

    source_fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    step = max(1, int(round(source_fps / target_fps)))
    out_dir.mkdir(parents=True, exist_ok=True)

    saved = 0
    idx = 0
    stem = video_path.stem

    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            if idx % step == 0:
                out_file = out_dir / f"{stem}_frame_{idx:06d}.jpg"
                cv2.imwrite(str(out_file), frame)
                saved += 1
            idx += 1
    finally:
        cap.release()

    return saved


def main() -> None:
    parser = argparse.ArgumentParser(description="Extract frames from softball game recordings.")
    parser.add_argument("video", type=Path, help="Path to recorded .mp4 softball game")
    parser.add_argument("--fps", type=float, default=2.0, help="Frames per second to sample (default: 2.0)")
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("broadcast_engine/dataset/raw_frames"),
        help="Output directory for extracted frames",
    )
    args = parser.parse_args()

    count = extract_frames(args.video, args.out, target_fps=args.fps)
    print(f"Extracted {count} frames to {args.out}")


if __name__ == "__main__":
    main()
