"""YOLO + OpenCV vision pipeline for recorded softball videos and live cameras."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from .calibration import (
    FieldCalibration,
    NormBox,
    distance_to_box,
    infer_strike_zone_from_batter,
    point_in_box,
)
from .events import EventBus, EventType, GameEvent

# Standard COCO class IDs used when running with a base YOLO model before fine-tuning
COCO_PERSON = 0
COCO_SPORTS_BALL = 32


class SoftballVisionPipeline:
    """Processes a video file or camera stream and publishes vision events onto EventBus."""

    def __init__(
        self,
        bus: EventBus,
        model_path: str = "yolov8n.pt",
        calibration: Optional[FieldCalibration] = None,
        auto_infer_zone: bool = True,
        way_outside_margin: float = 0.08,
    ) -> None:
        self.bus = bus
        self.model_path = model_path
        self.calibration = calibration or FieldCalibration()
        self.auto_infer_zone = auto_infer_zone
        self.way_outside_margin = way_outside_margin

    def _select_device(self) -> str:
        try:
            import torch

            return "cuda" if torch.cuda.is_available() else "cpu"
        except ImportError:
            return "cpu"

    def process_video(
        self,
        source: str | int,
        frame_stride: int = 2,
        max_frames: int | None = None,
        show_preview: bool = False,
    ) -> int:
        """Run YOLO inference over a video file (.mp4) or camera index/RTSP URL.

        Returns the number of frames processed.
        """
        import cv2
        from ultralytics import YOLO

        device = self._select_device()
        model = YOLO(self.model_path)
        cap = cv2.VideoCapture(source)
        if not cap.isOpened():
            raise RuntimeError(f"Unable to open video source: {source}")

        processed = 0
        frame_idx = 0
        last_crowd_emit = -100

        try:
            while True:
                ok, frame = cap.read()
                if not ok:
                    break
                frame_idx += 1
                if frame_stride > 1 and (frame_idx % frame_stride) != 0:
                    continue

                h, w = frame.shape[:2]
                results = model.predict(frame, device=device, verbose=False)
                processed += 1

                crowd_in_bleachers = 0
                active_strike_zone = self.calibration.strike_zone
                batter_candidates: list[NormBox] = []
                ball_centers: list[tuple[float, float, float]] = []

                for box in results[0].boxes:
                    cls_id = int(box.cls[0])
                    conf = float(box.conf[0])
                    x1, y1, x2, y2 = box.xyxyn[0].tolist()
                    cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0

                    if cls_id == COCO_PERSON:
                        if point_in_box(cx, cy, self.calibration.bleachers):
                            crowd_in_bleachers += 1
                        elif point_in_box(cx, cy, self.calibration.home_plate):
                            batter_candidates.append((x1, y1, x2, y2))
                    elif cls_id == COCO_SPORTS_BALL:
                        ball_centers.append((cx, cy, conf))

                if self.auto_infer_zone and batter_candidates:
                    # Pick the largest person near home plate as the batter
                    batter_box = max(batter_candidates, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]))
                    active_strike_zone = infer_strike_zone_from_batter(batter_box)

                if frame_idx - last_crowd_emit >= 30:
                    self.bus.publish(
                        GameEvent(
                            type=EventType.CROWD_COUNT,
                            source="vision",
                            metadata={"count": crowd_in_bleachers},
                        )
                    )
                    last_crowd_emit = frame_idx

                for bx, by, conf in ball_centers:
                    if point_in_box(bx, by, active_strike_zone):
                        self.bus.publish(
                            GameEvent(type=EventType.PITCH_STRIKE, source="vision", confidence=conf)
                        )
                    else:
                        dist = distance_to_box(bx, by, active_strike_zone)
                        ev_type = (
                            EventType.PITCH_WAY_OUTSIDE
                            if dist >= self.way_outside_margin
                            else EventType.PITCH_BALL
                        )
                        self.bus.publish(GameEvent(type=ev_type, source="vision", confidence=conf))

                if show_preview:
                    annotated = results[0].plot()
                    cv2.imshow("Softball Vision Preview", annotated)
                    if cv2.waitKey(1) & 0xFF == ord("q"):
                        break

                if max_frames is not None and processed >= max_frames:
                    break
        finally:
            cap.release()
            if show_preview:
                cv2.destroyAllWindows()

        return processed
