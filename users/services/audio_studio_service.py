"""Server-side audio trimming, splicing, and normalization via ffmpeg."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any


def is_ffmpeg_available() -> bool:
    """Return True if ffmpeg is available on PATH."""
    return shutil.which('ffmpeg') is not None


def transcode_to_mp3(uploaded_file: Any) -> bytes:
    """Transcode any ffmpeg-supported audio file (e.g. ALAC/AAC .m4a) into a browser-playable MP3."""
    if not uploaded_file:
        raise ValueError("No audio file provided.")
    if not is_ffmpeg_available():
        raise RuntimeError("Audio transcoding requires ffmpeg on the server.")

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        ext = Path(getattr(uploaded_file, 'name', '') or 'audio.m4a').suffix.lower() or '.m4a'
        in_path = tmp_path / f"source{ext}"
        out_path = tmp_path / "preview.mp3"
        if hasattr(uploaded_file, 'seek'):
            uploaded_file.seek(0)
        with open(in_path, 'wb') as fh:
            if hasattr(uploaded_file, 'chunks'):
                for chunk in uploaded_file.chunks():
                    fh.write(chunk)
            else:
                fh.write(uploaded_file.read())

        proc = subprocess.run(
            ['ffmpeg', '-y', '-i', str(in_path), '-vn', '-c:a', 'libmp3lame', '-b:a', '128k', str(out_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0 or not out_path.exists():
            err_tail = (proc.stderr or '').strip()[-300:]
            raise RuntimeError(f"ffmpeg failed to transcode audio: {err_tail}")
        return out_path.read_bytes()


def splice_audio_segments(
    uploaded_files: list[Any],
    segments: list[dict[str, Any]],
    max_duration_sec: float = 30.0,
) -> tuple[bytes, float]:
    """
    Trim and concatenate audio segments from one or more uploaded files into a single MP3.

    Each segment dict must include:
      - file_index (int): index into uploaded_files
      - start_sec (float): start timestamp >= 0
      - end_sec (float): end timestamp > start_sec
      - fade_in (bool, optional): apply 0.4s fade-in
      - fade_out (bool, optional): apply 0.4s fade-out
    """
    if not uploaded_files:
        raise ValueError("Please upload at least one audio file to splice.")
    if not segments:
        raise ValueError("Please add at least one segment to the splice mix.")

    cleaned_segments: list[dict[str, Any]] = []
    total_duration = 0.0
    for idx, seg in enumerate(segments):
        try:
            file_idx = int(seg.get('file_index', 0))
            start_sec = max(0.0, float(seg.get('start_sec', 0.0)))
            end_sec = float(seg.get('end_sec', 0.0))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid segment timing at position {idx + 1}.") from exc

        if file_idx < 0 or file_idx >= len(uploaded_files):
            raise ValueError(f"Segment {idx + 1} references a missing audio file.")
        dur = end_sec - start_sec
        if dur <= 0.1:
            raise ValueError(f"Segment {idx + 1} must be longer than 0.1 seconds.")
        total_duration += dur
        cleaned_segments.append({
            'file_index': file_idx,
            'start_sec': round(start_sec, 3),
            'end_sec': round(end_sec, 3),
            'dur': dur,
            'fade_in': bool(seg.get('fade_in', False)),
            'fade_out': bool(seg.get('fade_out', False)),
        })

    if total_duration > max_duration_sec + 0.05:
        raise ValueError(f"Total spliced clip cannot exceed {int(max_duration_sec)} seconds (got {total_duration:.1f}s).")
    if not is_ffmpeg_available():
        raise RuntimeError("Audio splicing requires ffmpeg on the server, which is not installed.")

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        input_paths: list[Path] = []
        for i, up_file in enumerate(uploaded_files):
            ext = Path(getattr(up_file, 'name', '') or 'audio.mp3').suffix.lower() or '.mp3'
            if ext not in {'.mp3', '.wav', '.m4a', '.ogg', '.aac', '.flac', '.webm'}:
                ext = '.mp3'
            dest = tmp_path / f"input_{i}{ext}"
            if hasattr(up_file, 'seek'):
                up_file.seek(0)
            with open(dest, 'wb') as fh:
                if hasattr(up_file, 'chunks'):
                    for chunk in up_file.chunks():
                        fh.write(chunk)
                else:
                    fh.write(up_file.read())
            input_paths.append(dest)

        cmd = ['ffmpeg', '-y']
        for p in input_paths:
            cmd.extend(['-i', str(p)])

        filter_parts: list[str] = []
        concat_labels: list[str] = []
        for idx, seg in enumerate(cleaned_segments):
            in_ref = f"[{seg['file_index']}:a]"
            chain = f"{in_ref}atrim=start={seg['start_sec']}:end={seg['end_sec']},asetpts=PTS-STARTPTS"
            fade_dur = min(0.4, seg['dur'] / 3.0)
            if seg['fade_in'] and fade_dur > 0.05:
                chain += f",afade=t=in:st=0:d={fade_dur:.2f}"
            if seg['fade_out'] and fade_dur > 0.05:
                fade_start = max(0.0, seg['dur'] - fade_dur)
                chain += f",afade=t=out:st={fade_start:.2f}:d={fade_dur:.2f}"
            out_label = f"[s{idx}]"
            filter_parts.append(f"{chain}{out_label}")
            concat_labels.append(out_label)

        concat_str = "".join(concat_labels) + f"concat=n={len(cleaned_segments)}:v=0:a=1[outa]"
        filter_parts.append(concat_str)

        out_path = tmp_path / "spliced_output.mp3"
        cmd.extend([
            '-filter_complex', ';'.join(filter_parts),
            '-map', '[outa]',
            '-c:a', 'libmp3lame',
            '-b:a', '128k',
            str(out_path),
        ])

        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0 or not out_path.exists():
            err_tail = (proc.stderr or '').strip()[-300:]
            raise RuntimeError(f"ffmpeg failed to splice audio: {err_tail}")

        return out_path.read_bytes(), round(total_duration, 1)
