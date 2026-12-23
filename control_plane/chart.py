"""Turns latency numbers into the coordinates of an SVG line chart."""

from dataclasses import dataclass

WIDTH, HEIGHT = 760, 220
LEFT, RIGHT, TOP, BOTTOM = 56, 12, 12, 26


@dataclass
class LatencyBucket:
    label: str
    p50: float | None  # None if there were no requests
    p95: float | None


def round_up(value: float) -> float:
    """The next "nice" number for the top of the axis: 1, 2, 5, 10, 20, 50..."""
    step = 1
    while True:
        for factor in (1, 2, 5):
            if factor * step >= value:
                return factor * step
        step *= 10


def build_chart(buckets: list[LatencyBucket]) -> dict:
    top_value = round_up(max([bucket.p95 or 0 for bucket in buckets] + [1]))
    slot_width = (WIDTH - LEFT - RIGHT) / len(buckets)

    def x(index: int) -> float:
        return round(LEFT + slot_width * (index + 0.5), 1)

    def y(value: float) -> float:
        return round(TOP + (HEIGHT - TOP - BOTTOM) * (1 - value / top_value), 1)

    def segments(values: list[float | None]) -> list[list[tuple[float, float]]]:
        """Splits the line where data is missing, so that a gap is not drawn as a value."""
        result, current = [], []
        for index, value in enumerate(values):
            if value is None:
                if current:
                    result.append(current)
                current = []
            else:
                current.append((x(index), y(value)))
        return result + [current] if current else result

    label_every = max(1, len(buckets) // 6)
    return {
        "width": WIDTH,
        "height": HEIGHT,
        "left": LEFT,
        "right": WIDTH - RIGHT,
        "top": TOP,
        "bottom": HEIGHT - BOTTOM,
        "slot_width": round(slot_width, 1),
        "grid": [{"y": y(top_value * part), "value": top_value * part} for part in (0, 0.5, 1)],
        "p50": segments([bucket.p50 for bucket in buckets]),
        "p95": segments([bucket.p95 for bucket in buckets]),
        "slots": [
            {
                "x": x(index),
                "label": bucket.label,
                "show_label": index % label_every == 0,
                "p50": bucket.p50,
                "p95": bucket.p95,
            }
            for index, bucket in enumerate(buckets)
        ],
    }
