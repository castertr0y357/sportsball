"""Field/zone calibration and automatic strike-zone inference from batter pose/box."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
from pathlib import Path
from typing import Tuple

# Normalized (x1, y1, x2, y2) in [0.0, 1.0]
NormBox = Tuple[float, float, float, float]


@dataclass
class FieldCalibration:
    """Resolution-independent normalized ROIs for a fixed camera angle."""

    strike_zone: NormBox = (0.45, 0.42, 0.55, 0.62)
    home_plate: NormBox = (0.44, 0.63, 0.56, 0.72)
    bleachers: NormBox = (0.05, 0.10, 0.35, 0.40)

    def save(self, path: Path | str) -> None:
        Path(path).write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: Path | str) -> FieldCalibration:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(
            strike_zone=tuple(data["strike_zone"]),
            home_plate=tuple(data["home_plate"]),
            bleachers=tuple(data["bleachers"]),
        )


def infer_strike_zone_from_batter(
    batter_bbox: NormBox,
    batter_side: str = "right",
) -> NormBox:
    """Estimate a normalized strike zone adjacent to a detected batter's bounding box.

    Uses standard softball strike-zone proportions (roughly knees-to-armpits,
    spanning ~28%–68% of the batter's height) shifted toward the plate side.
    """
    bx1, by1, bx2, by2 = batter_bbox
    bw = max(0.01, bx2 - bx1)
    bh = max(0.01, by2 - by1)

    zone_y1 = max(0.0, by1 + 0.28 * bh)
    zone_y2 = min(1.0, by1 + 0.68 * bh)
    zone_w = bw * 0.9

    if batter_side == "left":
        # Left-handed batter stands to the right of the plate from backstop view
        zone_x2 = max(0.0, bx1 - 0.1 * bw)
        zone_x1 = max(0.0, zone_x2 - zone_w)
    else:
        # Right-handed batter stands to the left of the plate from backstop view
        zone_x1 = min(1.0, bx2 + 0.1 * bw)
        zone_x2 = min(1.0, zone_x1 + zone_w)

    return (round(zone_x1, 4), round(zone_y1, 4), round(zone_x2, 4), round(zone_y2, 4))


def point_in_box(px: float, py: float, box: NormBox) -> bool:
    """Return True if normalized point (px, py) falls inside normalized box."""
    x1, y1, x2, y2 = box
    return x1 <= px <= x2 and y1 <= py <= y2


def distance_to_box(px: float, py: float, box: NormBox) -> float:
    """Euclidean distance from normalized point (px, py) to box (0.0 if inside)."""
    x1, y1, x2, y2 = box
    dx = max(x1 - px, 0.0, px - x2)
    dy = max(y1 - py, 0.0, py - y2)
    return (dx * dx + dy * dy) ** 0.5
