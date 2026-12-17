"""Softball game state machine with automatic rule enforcement and undo support."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, replace
from typing import List

from .events import EventType, GameEvent


@dataclass
class SoftballGameState:
    """Snapshot of the current softball game state."""

    inning: int = 1
    is_top_inning: bool = True
    outs: int = 0
    balls: int = 0
    strikes: int = 0
    consecutive_balls: int = 0
    home_score: int = 0
    away_score: int = 0
    crowd_count: int = 0

    def summary(self) -> str:
        half = "Top" if self.is_top_inning else "Bot"
        return (
            f"{half} {self.inning} | Away {self.away_score} - Home {self.home_score} | "
            f"Count: {self.balls}-{self.strikes} | Outs: {self.outs} | Crowd: {self.crowd_count}"
        )


class SoftballStateMachine:
    """Enforces softball rules automatically and maintains an undo history stack."""

    def __init__(self, initial_state: SoftballGameState | None = None) -> None:
        self.state: SoftballGameState = initial_state or SoftballGameState()
        self._history: List[SoftballGameState] = []

    def _push_history(self) -> None:
        self._history.append(deepcopy(self.state))

    def _reset_count(self) -> None:
        self.state.balls = 0
        self.state.strikes = 0
        self.state.consecutive_balls = 0

    def _record_out(self) -> None:
        self._reset_count()
        self.state.outs += 1
        if self.state.outs >= 3:
            self.state.outs = 0
            if self.state.is_top_inning:
                self.state.is_top_inning = False
            else:
                self.state.is_top_inning = True
                self.state.inning += 1

    def _add_runs(self, runs: int) -> None:
        if runs <= 0:
            return
        if self.state.is_top_inning:
            self.state.away_score += runs
        else:
            self.state.home_score += runs

    def apply_event(self, event: GameEvent) -> SoftballGameState:
        """Apply a GameEvent to the state machine and return the updated state."""
        if event.type == EventType.CROWD_COUNT:
            count = int(event.metadata.get("count", self.state.crowd_count))
            self.state = replace(self.state, crowd_count=max(0, count))
            return self.state

        self._push_history()

        if event.type == EventType.PITCH_STRIKE:
            self.state.consecutive_balls = 0
            self.state.strikes += 1
            if self.state.strikes >= 3:
                self._record_out()

        elif event.type in (EventType.PITCH_BALL, EventType.PITCH_WAY_OUTSIDE):
            self.state.balls += 1
            self.state.consecutive_balls += 1
            if self.state.balls >= 4:
                self._reset_count()

        elif event.type == EventType.OUT:
            self._record_out()

        elif event.type == EventType.SAFE:
            self._reset_count()

        elif event.type == EventType.RUN_SCORED:
            runs = int(event.metadata.get("runs", 1))
            self._add_runs(runs)

        elif event.type == EventType.HOME_RUN:
            runs = int(event.metadata.get("runs", 1))
            self._add_runs(runs)
            self._reset_count()

        return self.state

    def undo(self) -> SoftballGameState:
        """Revert to the previous game state, if any history exists."""
        if self._history:
            self.state = self._history.pop()
        return self.state
