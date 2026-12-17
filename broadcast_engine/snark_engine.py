"""Snark & Broadcast Decision Engine with cooldowns, shuffle-without-repeat, and clip fallback."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import json
from pathlib import Path
import random
import time
from typing import Any, Dict, List

from .events import GameEvent
from .game_state import SoftballGameState

AUDIO_EXTENSIONS = {".wav", ".mp3", ".ogg", ".m4a"}


@dataclass
class ClipDecision:
    """Result of evaluating a GameEvent against snark/broadcast rules."""

    rule_id: str
    category: str
    caption: str
    clip_path: Path | None = None


class SnarkDecisionEngine:
    """Maps (GameEvent, SoftballGameState) -> ClipDecision with cooldowns & non-repeating shuffle."""

    def __init__(
        self,
        rules_path: Path | str | None = None,
        clips_dir: Path | str | None = None,
        mute_comedy: bool = False,
    ) -> None:
        base_dir = Path(__file__).resolve().parent
        self.rules_path = Path(rules_path) if rules_path else base_dir / "config" / "snark_rules.json"
        self.clips_dir = Path(clips_dir) if clips_dir else base_dir / "clips"
        self.mute_comedy = mute_comedy

        self._rules: List[Dict[str, Any]] = self._load_rules()
        self._last_played: Dict[str, float] = {}
        self._shuffled_pools: Dict[str, List[Path]] = defaultdict(list)

    def _load_rules(self) -> List[Dict[str, Any]]:
        data = json.loads(self.rules_path.read_text(encoding="utf-8"))
        rules = data.get("rules", [])
        return sorted(rules, key=lambda r: r.get("priority", 0), reverse=True)

    @staticmethod
    def _conditions_met(rule: Dict[str, Any], state: SoftballGameState) -> bool:
        cond = rule.get("conditions") or {}
        if "min_consecutive_balls" in cond and state.consecutive_balls < cond["min_consecutive_balls"]:
            return False
        if "max_crowd_count" in cond and state.crowd_count > cond["max_crowd_count"]:
            return False
        return True

    def _pick_clip(self, category: str) -> Path | None:
        cat_dir = self.clips_dir / category
        if not cat_dir.is_dir():
            return None

        if not self._shuffled_pools[category]:
            files = [p for p in cat_dir.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS]
            if not files:
                return None
            random.shuffle(files)
            self._shuffled_pools[category] = files

        return self._shuffled_pools[category].pop()

    def evaluate(
        self,
        event: GameEvent,
        state: SoftballGameState,
        now: float | None = None,
    ) -> ClipDecision | None:
        """Return a ClipDecision if a rule matches and is off cooldown, else None."""
        if self.mute_comedy and event.type.value != "instant_replay":
            return None

        current_time = time.time() if now is None else now

        for rule in self._rules:
            if rule.get("event") != event.type.value:
                continue
            if not self._conditions_met(rule, state):
                continue

            category = rule["category"]
            cooldown = float(rule.get("cooldown_seconds", 0))
            last_time = self._last_played.get(category)
            if last_time is not None and (current_time - last_time) < cooldown:
                continue

            self._last_played[category] = current_time
            return ClipDecision(
                rule_id=rule["id"],
                category=category,
                caption=rule.get("caption", ""),
                clip_path=self._pick_clip(category),
            )

        return None
