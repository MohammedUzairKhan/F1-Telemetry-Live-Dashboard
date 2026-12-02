"""Small text-formatting helpers used by the panels."""
import dataclasses
from typing import Iterable, List, Optional


def format_ms(milliseconds: Optional[int]) -> str:
    """83456 -> '1:23.456'. Zero or None shows as a placeholder."""
    if not milliseconds:
        return "--:--.---"
    minutes, remainder = divmod(int(milliseconds), 60_000)
    seconds, millis = divmod(remainder, 1000)
    return f"{minutes}:{seconds:02d}.{millis:03d}"


def make_progress_bar(fraction: float, width: int = 40) -> str:
    fraction = max(0.0, min(1.0, fraction))
    filled = int(round(fraction * width))
    return "[" + "#" * filled + "-" * (width - filled) + "]"


def hex_rows(data: bytes, bytes_per_row: int = 19, indent: str = "  ") -> List[str]:
    if not data:
        return [indent + "(none yet)"]
    return [
        indent + data[start:start + bytes_per_row].hex(" ")
        for start in range(0, len(data), bytes_per_row)
    ]


def dataclass_field_lines(
    obj,
    fields_per_line: int = 3,
    skip: Iterable[str] = ("raw", "raw_bytes"),
    indent: str = "  ",
) -> List[str]:
    """Show every field of a dataclass as 'name=value'.

    Because it reads the fields itself, adding a field to a dataclass makes it
    show up on screen automatically.
    """
    skipped = set(skip)
    entries = []
    for dataclass_field in dataclasses.fields(obj):
        if dataclass_field.name in skipped:
            continue
        value = getattr(obj, dataclass_field.name)
        text = f"{value:.2f}" if isinstance(value, float) else str(value)
        entries.append(f"{dataclass_field.name}={text}")
    return [
        indent + "   ".join(entries[start:start + fields_per_line])
        for start in range(0, len(entries), fields_per_line)
    ]


def format_delta_ms(milliseconds: Optional[float]) -> str:
    """+123 -> '+0.123', -1500 -> '-1.500'. None shows as a placeholder."""
    if milliseconds is None:
        return "--.---"
    sign = "+" if milliseconds >= 0 else "-"
    return f"{sign}{abs(milliseconds) / 1000:.3f}"


SPARK_LEVELS = " .:-=+*#%@"


def sparkline(values: List[Optional[float]], width: int, low: float, high: float) -> str:
    """values squeezed into `width` characters, each a level from SPARK_LEVELS (ASCII only)."""
    if not values or high <= low:
        return " " * width
    out = []
    for column in range(width):
        start = column * len(values) // width
        end = max(start + 1, (column + 1) * len(values) // width)
        chunk = [v for v in values[start:end] if v is not None]
        if not chunk:
            out.append(" ")
            continue
        level = (sum(chunk) / len(chunk) - low) / (high - low)
        out.append(SPARK_LEVELS[max(0, min(len(SPARK_LEVELS) - 1, int(level * (len(SPARK_LEVELS) - 1) + 0.5)))])
    return "".join(out)
