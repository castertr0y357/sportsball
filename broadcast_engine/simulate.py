"""Interactive CLI simulator for testing softball rules and snark triggers."""

from __future__ import annotations

from .events import EventBus, EventType, GameEvent
from .game_state import SoftballStateMachine
from .snark_engine import SnarkDecisionEngine

COMMANDS = {
    "s": ("Strike", EventType.PITCH_STRIKE),
    "b": ("Ball", EventType.PITCH_BALL),
    "w": ("Way Outside Pitch", EventType.PITCH_WAY_OUTSIDE),
    "o": ("Out", EventType.OUT),
    "safe": ("Safe on Base", EventType.SAFE),
    "r": ("Run Scored", EventType.RUN_SCORED),
    "hr": ("Home Run", EventType.HOME_RUN),
    "block": ("Blocked Shot (Basketball)", EventType.BLOCKED_SHOT),
    "deep": ("Deep Shot (Basketball)", EventType.DEEP_SHOT),
    "rep": ("Instant Replay", EventType.INSTANT_REPLAY),
}


def run_simulator() -> None:
    bus = EventBus()
    sm = SoftballStateMachine()
    snark = SnarkDecisionEngine()

    def on_event(event: GameEvent) -> None:
        state = sm.apply_event(event)
        decision = snark.evaluate(event, state)
        print(f"  STATE -> {state.summary()}")
        if decision:
            clip_info = decision.clip_path.name if decision.clip_path else "caption-only (no audio file)"
            print(f"  SNARK [{decision.rule_id}] -> \"{decision.caption}\" ({clip_info})")

    bus.subscribe(on_event)

    print("=== Church Sports Broadcast Simulator ===")
    print("Commands: s=Strike, b=Ball, w=Way Outside, o=Out, safe=Safe, r=Run, hr=Home Run")
    print("          block=Blocked Shot, deep=Deep Shot, rep=Instant Replay, u=Undo, m=Mute, q=Quit")
    print(f"  STATE -> {sm.state.summary()}\n")

    while True:
        cmd = input("Event> ").strip().lower()
        if cmd == "q":
            break
        if cmd == "u":
            state = sm.undo()
            print(f"  UNDO  -> {state.summary()}")
            continue
        if cmd == "m":
            snark.mute_comedy = not snark.mute_comedy
            print(f"  COMEDY MUTED = {snark.mute_comedy}")
            continue
        if cmd.startswith("crowd "):
            try:
                count = int(cmd.split()[1])
                bus.publish(GameEvent(type=EventType.CROWD_COUNT, metadata={"count": count}))
            except ValueError:
                print("  Usage: crowd <number>")
            continue
        if cmd in COMMANDS:
            _, ev_type = COMMANDS[cmd]
            bus.publish(GameEvent(type=ev_type, source="manual"))
        else:
            print("  Unknown command.")


if __name__ == "__main__":
    run_simulator()
