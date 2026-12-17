# AI Broadcast, Snark & Scorekeeping Engine

Modular broadcast, rules, and computer-vision engine for **Church Sports Leagues** (starting with softball).

## Quick Start (Interactive Simulator)
No GPU or external packages required to test the rules and snark engine:

```bash
python -m broadcast_engine.simulate
```

Try typing `w` (way outside pitch), `b` 3 times in a row, `crowd 2` then `hr`, or `u` (undo).

## Setting Up Vision & Training (RTX 5080)
> **Note on Python 3.14:** If PyTorch CUDA wheels for your RTX 5080 are not yet published for Python 3.14, create a dedicated Python 3.12 or 3.13 virtual environment before installing `broadcast_engine/requirements.txt`.

```bash
pip install -r broadcast_engine/requirements.txt
```

### 1. Extract Training Frames from Previous-Season Softball Recordings
```bash
python -m broadcast_engine.tools.extract_frames path/to/softball_game.mp4 --fps 2
```
Extracted `.jpg` frames land in `broadcast_engine/dataset/raw_frames/` for labeling (e.g., `yellow_softball`, `bat`, `home_plate`, `batter`, `runner`) in Roboflow or CVAT before fine-tuning YOLO on your RTX 5080.

### 2. Adding Custom Snark Audio Clips
Drop `.wav` or `.mp3` files into `broadcast_engine/clips/<category>/` matching the categories in `broadcast_engine/config/snark_rules.json` (e.g., `clips/way_outside/juuuust_outside.wav`). If no audio files are present, the engine outputs captions.

### 3. Run Unit Tests
```bash
python -m unittest discover -s broadcast_engine/tests -v
```
