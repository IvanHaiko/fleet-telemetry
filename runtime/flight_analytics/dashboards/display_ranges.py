"""Value ranges and state colors of the recording-profile dashboards (ADR-0063).

One place for the ranges that `build_fleet_live.py` writes into the fleet
template and that the hand-maintained `live-sitl.json` and
`recording-stream.json` carry. Each range is sourced or a declared display
default; docs/reference/dashboard-ranges.md records which. Colors only mark a
value; they never change the value, its unit or its text. A missing value is
always grey *Unknown*, never green and never the color of the lowest range.
"""

from __future__ import annotations

GREY = "#808080"
AMBER = "orange"

type Document = dict[str, object]


def thresholds(base: str, *steps: tuple[float, str]) -> Document:
    """Absolute steps: `base` below the first value, each color from its value up."""
    return {
        "mode": "absolute",
        "steps": [
            {"color": base, "value": None},
            *({"color": color, "value": value} for value, color in steps),
        ],
    }


NEUTRAL = thresholds("transparent")


def unknown(index: int = 0) -> Document:
    """NULL or NaN displays as grey Unknown, whatever the thresholds say."""
    return {
        "type": "special",
        "options": {
            "match": "null+nan",
            "result": {"text": "Unknown", "color": GREY, "index": index},
        },
    }


def states(colors: dict[str, str]) -> list[Document]:
    """Color known state strings without changing their text; NULL is Unknown."""
    return [
        {
            "type": "value",
            "options": {
                state: {"color": color, "index": index}
                for index, (state, color) in enumerate(colors.items())
            },
        },
        unknown(len(colors)),
    ]


def column(
    name: str,
    width: int | None = None,
    *,
    steps: Document | None = None,
    colors: dict[str, str] | None = None,
    pattern: tuple[str, str] | None = None,
    description: str | None = None,
    no_value: str | None = None,
) -> Document:
    """One table override: fixed width, cell background from a range or state."""
    properties: list[Document] = []
    if width is not None:
        properties.append({"id": "custom.width", "value": width})
    if description is not None:
        properties.append({"id": "description", "value": description})
    if no_value is not None:
        properties.append({"id": "noValue", "value": no_value})
    mappings: list[Document] = []
    if colors is not None:
        mappings = states(colors)
    elif pattern is not None:
        regex, color = pattern
        mappings = [
            {
                "type": "regex",
                "options": {"pattern": regex, "result": {"color": color, "index": 0}},
            },
            unknown(1),
        ]
    elif steps is not None:
        mappings = [unknown()]
    if mappings:
        # Grafana's default base step is green; an unmapped state stays neutral.
        properties.append({"id": "thresholds", "value": steps or NEUTRAL})
        properties += [
            {"id": "mappings", "value": mappings},
            {
                "id": "custom.cellOptions",
                "value": {"type": "color-background", "mode": "basic"},
            },
        ]
    return {"matcher": {"id": "byName", "options": name}, "properties": properties}


# Battery remaining. Red holds PX4's BAT_LOW_THR (0.15), BAT_CRIT_THR (0.07)
# and BAT_EMERGEN_THR (0.05) defaults; 25 and 75 are the maintainer's display
# boundaries, so red starts ten points before PX4 reports the battery low.
BATTERY_PERCENT = thresholds("red", (25, AMBER), (75, "green"))
BATTERY_FRACTION = thresholds("red", (0.25, AMBER), (0.75, "green"))
# Receipt and status ages. The live view turns a vehicle stale or unknown
# above 3 s (LIVE_LIMIT_MS, ADR-0047); amber starts after one missed 1 Hz
# heartbeat.
AGE_S = thresholds("green", (2, AMBER), (3, "red"))
AGE_MS = thresholds("green", (2000, AMBER), (3000, "red"))
# Height above home against the 120 m open-category limit of EU 2019/947;
# amber from 100 m is a display default. Home is not ground level.
ABOVE_HOME_M = thresholds("green", (100, AMBER), (120, "red"))
# Ground speed has no range: each vehicle's speed limit is its own
# MPC_XY_VEL_MAX (0.25 to 12 m/s in the recorded flights), which the
# telemetry does not carry, so one fleet-wide range would show false greens.
# Run-health counts: any violation of a contract rule fails (ADR-0056). Zero
# stays neutral: a check that never ran also counts zero, so only the state
# column may show green.
VIOLATIONS = thresholds("transparent", (1, "red"))
# F09 association: a matched age is at most 1 s inclusive (max_age_us).
MATCH_AGE_S = thresholds("green", (1.000001, "red"))

CONNECTION = {"observed": "green", "stale": "red", "ended": "blue", "unknown": GREY}
PLAYER = {
    "starting": "blue",
    "running": "green",
    "paused": AMBER,
    "ended": "blue",
    "stopped": AMBER,
    "failed": "red",
}
PIPELINE = {
    "running": "green",
    "paused": AMBER,
    "completed": "blue",
    "stopped": AMBER,
    "failed": "red",
}
HEALTH = {"ok": "green", "warn": AMBER, "fail": "red", "unknown": GREY}
LIVE_ASSOCIATION = {
    "receipt_ordered": "green",
    "stale": AMBER,
    "unknown_after_restart": GREY,
    "none": GREY,
}
RECORDED_ASSOCIATION = {
    "matched": "green",
    "stale": AMBER,
    "rejection_gap": AMBER,
    "recording_gap": AMBER,
    "before_first": GREY,
}
EXPLANATION = {
    "advancing": "green",
    "completed": "blue",
    "replay_waiting": "blue",
    "replay_ended": "blue",
    "replay_paused": AMBER,
    "archive_behind": AMBER,
    "serving_behind": AMBER,
    "source_silent": "red",
    "unknown": GREY,
}
ARMED = {"armed": "blue", "disarmed": "transparent", "unknown": GREY}
