# AI Broadcast, Snark & Autonomous Scorekeeping Blueprint

## 1. Vision & Goals

Build a local, gaming-laptop-powered **AI Broadcast & Scorekeeping Engine** for Church Sports Leagues—starting with **softball** and extensible to **basketball** and other sports.

### Core Objectives
* **Dual-Output Broadcast:**
  * **Live PA Audio:** Play commentary clips, walk-up music, and sound effects over the field/gym PA speaker in real time.
  * **Dubbed YouTube Recording:** Produce a ready-to-upload `.mp4` with live scoreboard overlays, ambient field audio, and dubbed commentary—zero post-game video editing required.
* **Video-Game Style Commentary & Snark:**
  * Use pre-recorded, curated audio clips (recorded by volunteers or pre-generated via TTS) instead of live LLMs for `<200ms` reaction time, zero API cost, offline reliability, and 100% family-friendly control.
* **1-Button Instant Replay / Coach's Challenge:**
  * Keep a rolling video buffer in RAM to review disputed plays in slow motion (`0.25x` / `0.5x`) while entertaining the crowd with review music.
* **Progressive Autonomy (Volunteer-Friendly → Zero Scorekeeper):**
  * **Immediate goal:** Empower an inexperienced volunteer scorekeeper with an "Autopilot + 1-Tap Override" tablet UI so they never have to memorize rules.
  * **Long-term goal:** Reach **Zero-Scorekeeper Autonomous Mode**, where computer vision + umpire audio handle scorekeeping and broadcast triggers automatically.

---

## 2. System Architecture

### Hardware Stack
* **Compute Hub:** Gaming laptop with an NVIDIA RTX GPU (e.g., RTX 4060+ with 8GB+ VRAM) for simultaneous YOLO inference and OBS NVENC hardware encoding.
* **Primary Camera:** Fixed 60fps wide-angle 4K PoE IP camera (or USB/HDMI capture) mounted behind the backstop (softball) or at mid-court (basketball). Fixed mounting allows one-time court/strike-zone homography calibration per game.
* **Audio Input (Optional / Stage 2+):** Field/umpire microphone for ambient crowd levels and local umpire keyword spotting.
* **Audio Output:** Laptop headphone/line-out or Bluetooth feed into the field PA system (isolated from field mic to prevent feedback).
* **Stage 3 Umpire Fallback (Optional):** `$15` Bluetooth pocket clicker for the umpire/referee to trigger Instant Replay or undo a rare AI misread.

### Software Pipeline

```
[Backstop Camera (RTSP/USB)] ──┐
                               ├──► [Python CV & Audio Engine]
[Field / Umpire Mic] ──────────┘    (YOLO + supervision + faster-whisper/OpenWakeWord)
                                               │
                                               ▼
                                     [Unified Event Bus]
                                   (pitch, swing, hit, out, etc.)
                                               │
                 ┌─────────────────────────────┴─────────────────────────────┐
                 ▼                                                           ▼
   [Game State Machine &                                       [Django Web App (Church Sports Leagues)]
    Snark Decision Engine]                                      ├── Live Scoreboard Browser Source (OBS)
   (Rules + Cooldown/Shuffle)                                   └── Volunteer Override & Soundboard UI
                 │                                                           │
                 └─────────────────────────────┬─────────────────────────────┘
                                               ▼
                                  [OBS Studio (obs-websocket)]
                                   ├── YouTube Ready .mp4 Recording (NVENC)
                                   ├── Live PA Audio Monitor (Clips & SFX only)
                                   └── Rolling 30s Replay Buffer (Instant Replay)
```

---

## 3. Snark & Broadcast Decision Engine

Instead of generating commentary on the fly, the **Decision Engine** combines the **incoming event** with **current game state** (inning, count, outs, score differential, crowd count) and maps `(Event + Context) -> Clip Category`.

### Audio Queue & Cooldown Rules
* **Audio Queue:** Prevents the AI from talking over itself or a sound effect just triggered by the operator.
* **Cooldown & Shuffle:** Tracks recently played clips per category so the same joke never repeats twice in an inning.
* **Mute Comedy Toggle:** Single button on the operator/volunteer UI to pause snark while keeping scorekeeping and overlays active.

### Wishlist Trigger Mapping

| Snarky Line / Feature | Trigger Type | Logic / Condition | Implementation Stage |
| :--- | :--- | :--- | :--- |
| *"How can he lay off pitches that close?"* | **Game State** | `consecutive_balls >= 3` (tracked automatically by the state machine). | **Stage 1 (Trivial)** |
| *"He said, not in my house."* | **1-Tap Soundboard** | Dedicated button on the operator deck (blocks happen too fast for reliable single-camera CV initially; can add CV later). | **Stage 1 (Manual)** |
| *"Listen to the roar of the crowd."* | **Vision / Audio** | Count `person` detections inside the calibrated bleachers ROI (`< 5` people) **or** check if field mic dB stays low right after a big play. | **Stage 2 (Easy)** |
| *"Juuuust a bit outside."* | **Vision (Softball)** | Ball trajectory crosses `> 2 ft` outside the calibrated strike-zone box behind home plate. | **Stage 2 (Medium)** |
| *"From his Mom's house."* | **Vision (Basketball)** | Shot trajectory originates behind a calibrated deep-3 / half-court arc. | **Stage 2 (Medium)** |

### Instant Replay / Coach's Challenge Workflow
1. Operator (or umpire via Stage 3 clicker/voice) triggers **`INSTANT REPLAY`**.
2. Python sends an `obs-websocket` command to save the **OBS Replay Buffer** (last 15–30 seconds).
3. Laptop automatically opens the saved clip in a slow-motion player (`0.25x` / `0.5x` with frame-by-frame scrubbing) for the umpire/referee.
4. Simultaneously, OBS displays an **`OFFICIAL REVIEW`** banner on the YouTube recording and routes **Jeopardy / elevator music** to the PA speaker until the review ends.

---

## 4. Three-Stage Implementation Roadmap

Because every stage publishes to the same **Unified Event Bus**, the Broadcast Engine, OBS integration, and Django scoreboard overlay never need to be rewritten as automation increases.

### Stage 1: Broadcast Engine + Auto-Rules (No ML Required)
* **Goal:** Prove the entertainment value, audio mixing, and YouTube recording workflow at a live game.
* **Deliverables:**
  * Game State Machine (enforces balls/strikes, walks, outs, inning flips automatically).
  * Snark Decision Engine + Audio Queue + Soundboard Deck (walk-up songs, *Sad Trombone*, *Benny Hill*, *Crickets*, *Airhorn*).
  * `obs-websocket` integration (live Django Browser Source scoreboard, Replay Buffer, PA audio routing).
  * Dummy-proof tablet UI for a volunteer scorekeeper.

### Stage 2: AI Co-Pilot ("Autopilot + 1-Tap Override")
* **Goal:** Take 80–90% of the mental load off an inexperienced volunteer.
* **Deliverables:**
  * **Vision Engine (YOLO + `supervision`):** Detects pitch, swing, strike-zone crossing, home-plate runner crossings, and bleachers crowd count.
  * **Audio Engine (`faster-whisper` / OpenWakeWord):** Listens to the umpire/referee mic for *"STRIKE!"*, *"BALL!"*, *"OUT!"*, *"SAFE!"*, or whistle events.
  * **Co-Pilot UI:** AI auto-commits high-confidence calls and flashes a 5-second **`AI called: BALL [ Undo / Change to Strike ]`** banner. For balls hit into play, the tablet pops up plain-English buttons: `[ Batter is Out ]` `[ Safe on Base ]` `[ Run Scored (+1) ]` `[ Home Run! ]`.

### Stage 3: Zero-Scorekeeper Autonomous Mode
* **Goal:** Run a full game without a dedicated table volunteer.
* **Deliverables:**
  * High-confidence fusion between **Camera Vision** + **Umpire Audio** commits all standard plays automatically.
  * Umpire carries a `$15` Bluetooth pocket clicker (or uses voice wake-words like *"Hey Ref, undo"* / *"Hey Ref, replay"*) for rare overrides and Instant Replay challenges.

---

## 5. Bootstrapping with Previous-Season Softball Recordings

Existing softball game videos from previous seasons give this project a massive head start before opening day:

1. **Offline Dataset Creation & YOLO Fine-Tuning:**
   * Extract representative frames/clips across different lighting conditions (sunny, overcast, dusk).
   * Label softball-specific classes—`yellow_softball`, `bat`, `home_plate`, `batter`, `catcher`, `runner`—using tools like **Roboflow** or **CVAT**, then fine-tune a lightweight YOLO model on the gaming laptop.
2. **Virtual Game Replay ("Dry-Run Simulator"):**
   * Stream recorded games directly into the Python CV pipeline and OBS as a virtual camera source.
   * Test and tune strike-zone calibration, event detection accuracy, Snark Decision Engine timing, scoreboard overlays, and dubbed YouTube `.mp4` exports **indoors** without waiting for a live game.
3. **Audio & Crowd Threshold Mining:**
   * Run `faster-whisper` / OpenWakeWord and dB-level checks against the old recordings to calibrate umpire keyword detection and ambient crowd thresholds for *"Listen to the roar of the crowd."*
