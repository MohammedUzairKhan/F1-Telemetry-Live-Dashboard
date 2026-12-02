"""Small types shared by several packet files."""
from dataclasses import dataclass
from typing import List, Optional, Tuple

# The game orders per-wheel arrays as: rear left, rear right, front left, front right.
# For display we use the order people read a car in: FL FR / RL RR.
WHEEL_ATTRIBUTES_IN_DISPLAY_ORDER = ("front_left", "front_right", "rear_left", "rear_right")
WHEEL_LABELS = {
    "front_left": "FL", "front_right": "FR",
    "rear_left": "RL", "rear_right": "RR",
}


@dataclass
class WheelValues:
    """One value per wheel, with readable names instead of array positions."""
    rear_left: Optional[float]
    rear_right: Optional[float]
    front_left: Optional[float]
    front_right: Optional[float]

    @classmethod
    def from_game_order(cls, rear_left, rear_right, front_left, front_right) -> "WheelValues":
        """Build from the order the game sends arrays in (RL, RR, FL, FR)."""
        return cls(rear_left=rear_left, rear_right=rear_right,
                   front_left=front_left, front_right=front_right)

    def display_order(self) -> List[Optional[float]]:
        """Values as [FL, FR, RL, RR]."""
        return [getattr(self, name) for name in WHEEL_ATTRIBUTES_IN_DISPLAY_ORDER]

    def highest(self) -> Optional[Tuple[str, float]]:
        """(wheel attribute name, value) of the largest value, ignoring None."""
        candidates = [(name, getattr(self, name)) for name in WHEEL_ATTRIBUTES_IN_DISPLAY_ORDER
                      if getattr(self, name) is not None]
        return max(candidates, key=lambda pair: pair[1]) if candidates else None

    def __str__(self) -> str:
        parts = []
        for name in WHEEL_ATTRIBUTES_IN_DISPLAY_ORDER:
            value = getattr(self, name)
            text = "--" if value is None else f"{value:.1f}"
            parts.append(f"{WHEEL_LABELS[name]} {text}")
        return "[" + "  ".join(parts) + "]"
