"""Bounded pointer policies for the day planner, cube and heat-feedback fixtures."""

import re

_HEAT_LIMITS = (154, 124)
_SIGNALS = ("HOT", "WARM", "COLD", "ICE COLD")
_CALENDAR_WINDOWS = {"8AM and 12PM": (16, 24), "12PM and 4PM": (24, 32), "4PM and 8PM": (32, 40)}
_DURATIONS = {"0.5 hours": 1, "1 hour": 2, "1.5 hours": 3, "30 mins": 1, "60 mins": 2, "90 mins": 3}
_HEAT_PROBES = tuple((x, y) for y in (15, 44, 72, 100, 119) for x in (15, 40, 65, 90, 115, 140))


def _slot_range(start, end):
    if (
        type(start) is not int
        or type(end) is not int
        or not 0 <= start <= end < 48
        or end - start > 2
    ):
        raise ValueError("MiniWoB slot range must cover one to three half-hours in one day")
    return start, end


def _appointment_range(observation, kind):
    match = re.fullmatch(rf"{kind}:([0-9]{{1,2}}),([0-9]{{1,2}})", observation)
    if match is None:
        raise ValueError("Invalid MiniWoB calendar appointment")
    start, end = map(int, match.groups())
    if not 0 <= start < end <= 48:
        raise ValueError("Invalid MiniWoB calendar appointment range")
    return start, end


def _planner_reference(task, goal, frame, steps):
    match = re.fullmatch(
        r'Create a ([0-9.]+ (?:hours?|mins)) event named "([A-Za-z]+)", between (.+)\.', goal
    )
    if match is None or match[1] not in _DURATIONS or match[3] not in _CALENDAR_WINDOWS:
        raise ValueError("Unrecognized MiniWoB calendar goal")
    if len(frame.context) == 4:
        return {"type": "submit"} if frame.value == match[2] else {"type": "fill", "text": match[2]}
    occupied = [_appointment_range(entry, "busy") for entry in frame.context]
    left, right = _CALENDAR_WINDOWS[match[3]]
    duration = _DURATIONS[match[1]]
    for start in range(left, right - duration + 1):
        end = start + duration
        if all(end <= busy_start or start >= busy_end for busy_start, busy_end in occupied):
            return {"type": "slot-range", "start": start, "end": end - 1}
    return None


def _cube_reference(task, goal, frame, steps):
    match = re.fullmatch(
        r'Move the cube around so that "([1-6])" is the active side facing the user\.', goal
    )
    if match is None:
        raise ValueError("Unrecognized MiniWoB cube goal")
    current = frame.context[0]
    if current == match[1]:
        return {"type": "submit"}
    if match[1] in ("1", "6"):
        direction = "up" if match[1] == "1" else "down"
    elif current in ("1", "6"):
        direction = "up" if current == "1" else "down"
    else:
        direction = "right"
    return {"type": "drag", "direction": direction}


def _heat_band(point, probe):
    square = (point[0] - probe[0]) ** 2 + (point[1] - probe[1]) ** 2
    return 0 if square < 25 else 1 if square < 100 else 2 if square < 1600 else 3


def _probe_score(sample, point):
    bands = [0, 0, 0, 0]
    for position in sample:
        bands[_heat_band(position, point)] += 1
    return sum(count * count for count in bands), -bands[0]


def _heat_reference(task, goal, frame, steps):
    previous = [
        ((step["action"]["x"], step["action"]["y"]), _SIGNALS.index(step["after"]["context"][0]))
        for step in steps
        if step["action"]["type"] == "probe"
    ]
    if frame.context == ("HOT",) and previous:
        x, y = previous[-1][0]
        return {"type": "point-click", "x": x, "y": y}
    possible = [
        (x, y)
        for x in range(5, 155)
        for y in range(5, 120)
        if all(_heat_band((x, y), point) == band for point, band in previous)
    ]
    if not possible:
        return None
    used = {point for point, _ in previous}
    sample = possible[:: max(1, len(possible) // 180)]
    candidates = sorted((set(_HEAT_PROBES) | set(sample[:: max(1, len(sample) // 40)])) - used)
    if not candidates:
        return None
    x, y = min(candidates, key=lambda point: _probe_score(sample, point))
    return {"type": "probe", "x": x, "y": y}


def _validate_pointer_frame(mode, context):
    if mode == "cube" and context[0] not in tuple("123456"):
        raise ValueError("Invalid MiniWoB active cube face")
    if mode == "heat-signal" and context[0] not in ("", *_SIGNALS):
        raise ValueError("Invalid MiniWoB heat signal")
    if mode == "day-planner":
        for row in context[:3]:
            _appointment_range(row, "busy")
        if len(context) == 4:
            _appointment_range(context[3], "draft")
        if len(context) == 5:
            _appointment_range(context[3], "created")


def _verify_pointer_transition(mode, frame, action, observed):
    if mode == "cube" and action.kind == "drag":
        return True
    if mode == "heat-signal":
        if action.kind == "probe" and (not observed.context[0] or observed.terminated):
            raise ValueError("MiniWoB heat probe did not return a signal")
        if action.kind == "point-click" and (observed.context[0] or not observed.terminated):
            raise ValueError("MiniWoB heat selection did not terminate the episode")
        return True
    if mode == "day-planner":
        if observed.context[:3] != frame.context[:3]:
            raise ValueError("MiniWoB calendar changed an existing appointment")
        if action.kind == "slot-range":
            start, end = action.order
            if observed.context[3:] != (f"draft:{start},{end + 1}",) or observed.terminated:
                raise ValueError("MiniWoB calendar did not select the requested hours")
            return True
        if action.kind == "submit":
            expected = (
                *frame.context[:3],
                frame.context[3].replace("draft:", "created:"),
                frame.value,
            )
            if observed.context != expected or not observed.terminated:
                raise ValueError("MiniWoB calendar did not create the selected appointment")
            return True
    return False


POINTER_REFERENCES = {
    "daily-calendar": _planner_reference,
    "drag-cube": _cube_reference,
    "hot-cold": _heat_reference,
}
