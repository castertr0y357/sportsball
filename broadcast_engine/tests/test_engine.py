"""Tests for SoftballStateMachine, SnarkDecisionEngine, and auto strike-zone inference."""

from pathlib import Path
import tempfile
import unittest

from broadcast_engine.calibration import infer_strike_zone_from_batter
from broadcast_engine.events import EventType, GameEvent
from broadcast_engine.game_state import SoftballStateMachine
from broadcast_engine.snark_engine import SnarkDecisionEngine


class TestSoftballStateMachine(unittest.TestCase):
    def test_three_strikes_records_out_and_resets_count(self) -> None:
        sm = SoftballStateMachine()
        sm.apply_event(GameEvent(type=EventType.PITCH_BALL))
        sm.apply_event(GameEvent(type=EventType.PITCH_STRIKE))
        sm.apply_event(GameEvent(type=EventType.PITCH_STRIKE))
        self.assertEqual((sm.state.balls, sm.state.strikes, sm.state.outs), (1, 2, 0))

        sm.apply_event(GameEvent(type=EventType.PITCH_STRIKE))
        self.assertEqual((sm.state.balls, sm.state.strikes, sm.state.outs), (0, 0, 1))

    def test_four_balls_resets_count(self) -> None:
        sm = SoftballStateMachine()
        for _ in range(3):
            sm.apply_event(GameEvent(type=EventType.PITCH_BALL))
        self.assertEqual(sm.state.balls, 3)
        self.assertEqual(sm.state.consecutive_balls, 3)

        sm.apply_event(GameEvent(type=EventType.PITCH_BALL))
        self.assertEqual(sm.state.balls, 0)
        self.assertEqual(sm.state.consecutive_balls, 0)

    def test_three_outs_flips_half_inning_and_increments_inning(self) -> None:
        sm = SoftballStateMachine()
        self.assertTrue(sm.state.is_top_inning)
        for _ in range(3):
            sm.apply_event(GameEvent(type=EventType.OUT))
        self.assertFalse(sm.state.is_top_inning)
        self.assertEqual(sm.state.inning, 1)

        for _ in range(3):
            sm.apply_event(GameEvent(type=EventType.OUT))
        self.assertTrue(sm.state.is_top_inning)
        self.assertEqual(sm.state.inning, 2)

    def test_undo_reverts_last_state_change(self) -> None:
        sm = SoftballStateMachine()
        sm.apply_event(GameEvent(type=EventType.RUN_SCORED, metadata={"runs": 2}))
        self.assertEqual(sm.state.away_score, 2)
        sm.undo()
        self.assertEqual(sm.state.away_score, 0)


class TestSnarkDecisionEngine(unittest.TestCase):
    def test_way_outside_and_cooldown(self) -> None:
        sm = SoftballStateMachine()
        snark = SnarkDecisionEngine()
        ev = GameEvent(type=EventType.PITCH_WAY_OUTSIDE)

        first = snark.evaluate(ev, sm.state, now=100.0)
        self.assertIsNotNone(first)
        self.assertEqual(first.rule_id, "way_outside")
        self.assertIn("outside", first.caption.lower())

        suppressed = snark.evaluate(ev, sm.state, now=105.0)
        self.assertIsNone(suppressed)

        after_cd = snark.evaluate(ev, sm.state, now=125.0)
        self.assertIsNotNone(after_cd)

    def test_consecutive_balls_snark(self) -> None:
        sm = SoftballStateMachine()
        snark = SnarkDecisionEngine()

        for i in range(2):
            ev = GameEvent(type=EventType.PITCH_BALL)
            sm.apply_event(ev)
            self.assertIsNone(snark.evaluate(ev, sm.state, now=10.0 + i))

        ev3 = GameEvent(type=EventType.PITCH_BALL)
        sm.apply_event(ev3)
        decision = snark.evaluate(ev3, sm.state, now=15.0)
        self.assertIsNotNone(decision)
        self.assertEqual(decision.rule_id, "lay_off_pitches")

    def test_empty_crowd_home_run_snark(self) -> None:
        sm = SoftballStateMachine()
        snark = SnarkDecisionEngine()
        sm.apply_event(GameEvent(type=EventType.CROWD_COUNT, metadata={"count": 2}))

        hr = GameEvent(type=EventType.HOME_RUN)
        sm.apply_event(hr)
        decision = snark.evaluate(hr, sm.state, now=50.0)
        self.assertIsNotNone(decision)
        self.assertEqual(decision.rule_id, "roar_of_crowd_hr")

    def test_mute_comedy_suppresses_snark_but_allows_replay(self) -> None:
        sm = SoftballStateMachine()
        snark = SnarkDecisionEngine(mute_comedy=True)
        self.assertIsNone(snark.evaluate(GameEvent(type=EventType.PITCH_WAY_OUTSIDE), sm.state, now=10.0))
        replay = snark.evaluate(GameEvent(type=EventType.INSTANT_REPLAY), sm.state, now=12.0)
        self.assertIsNotNone(replay)
        self.assertEqual(replay.rule_id, "official_review")

    def test_picks_audio_clip_when_present(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cat_dir = Path(tmp) / "way_outside"
            cat_dir.mkdir(parents=True)
            clip = cat_dir / "bob_uecker.wav"
            clip.write_bytes(b"RIFF")

            sm = SoftballStateMachine()
            snark = SnarkDecisionEngine(clips_dir=tmp)
            decision = snark.evaluate(GameEvent(type=EventType.PITCH_WAY_OUTSIDE), sm.state, now=10.0)
            self.assertIsNotNone(decision)
            self.assertEqual(decision.clip_path, clip)


class TestCalibration(unittest.TestCase):
    def test_infer_strike_zone_from_batter_bbox(self) -> None:
        # Right-handed batter on left side of plate
        zone = infer_strike_zone_from_batter((0.30, 0.30, 0.40, 0.80), batter_side="right")
        x1, y1, x2, y2 = zone
        self.assertGreater(x1, 0.40)
        self.assertLess(x2, 0.55)
        self.assertGreater(y1, 0.30)
        self.assertLess(y2, 0.80)


if __name__ == "__main__":
    unittest.main()
