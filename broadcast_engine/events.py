"""Unified event types and synchronous event bus for the broadcast engine."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from enum import Enum
import time
from typing import Any, Callable, Dict, List, Literal

EventSource = Literal["vision", "audio", "manual"]


class EventType(str, Enum):
    """Canonical game and broadcast events emitted by vision, audio, or UI."""

    PITCH_STRIKE = "pitch_strike"
    PITCH_BALL = "pitch_ball"
    PITCH_WAY_OUTSIDE = "pitch_way_outside"
    BALL_IN_PLAY = "ball_in_play"
    OUT = "out"
    SAFE = "safe"
    RUN_SCORED = "run_scored"
    HOME_RUN = "home_run"
    CROWD_COUNT = "crowd_count"
    BLOCKED_SHOT = "blocked_shot"
    DEEP_SHOT = "deep_shot"
    INSTANT_REPLAY = "instant_replay"


@dataclass
class GameEvent:
    """Single event emitted onto the EventBus."""

    type: EventType
    source: EventSource = "manual"
    confidence: float = 1.0
    timestamp: float = field(default_factory=time.time)
    metadata: Dict[str, Any] = field(default_factory=dict)


EventHandler = Callable[[GameEvent], None]


class EventBus:
    """Lightweight synchronous publish/subscribe bus."""

    def __init__(self) -> None:
        self._subscribers: Dict[EventType | None, List[EventHandler]] = defaultdict(list)

    def subscribe(self, handler: EventHandler, event_type: EventType | None = None) -> None:
        """Subscribe to a specific EventType, or None to receive all events."""
        self._subscribers[event_type].append(handler)

    def publish(self, event: GameEvent) -> None:
        """Dispatch an event to matching subscribers and wildcard subscribers."""
        for handler in self._subscribers.get(event.type, ()):
            handler(event)
        for handler in self._subscribers.get(None, ()):
            handler(event)
