"""Reference policies for local MiniWoB widgets and geometric observations."""

import re


def _click(label):
    return {"type": "click", "label": label}


def _submit():
    return {"type": "submit"}


def _clicked_label(task, goal, frame, steps):
    expressions = {
        "click-color": r"Click on the (\w+) colored box\.",
        "click-dialog-2": r'Click the button in the dialog box labeled "(.+)"\.',
        "click-widget": r'Click on a "(.+)" widget\.',
    }
    match = re.fullmatch(expressions[task], goal)
    if match is None:
        raise ValueError(f"Unrecognized goal for local MiniWoB task {task!r}")
    return _click(match[1])


def _calendar(task, goal, frame, steps):
    match = re.fullmatch(r"Select (12/([0-9]{2})/2016) as the date and hit submit\.", goal)
    if match is None:
        raise ValueError("Unrecognized date-picker goal")
    if frame.value == match[1]:
        return _submit()
    day = f"Day {int(match[2])}"
    return _click(day if day in frame.labels else "Date picker")


def _shade(task, goal, frame, steps):
    match = re.fullmatch(r"Select all the shades of (red|green|blue) and press Submit\.", goal)
    if match is None:
        raise ValueError("Unrecognized shade selection goal")
    for label, color, checked in zip(frame.labels, frame.context, frame.checked, strict=True):
        if (color == match[1]) != checked:
            return _click(label)
    return _submit()


def _cards(task, goal, frame, steps):
    numbers = {}
    for step in steps:
        for card in step["after"]["context"]:
            label, number = card.split(":")
            numbers[label] = int(number)
    for label in frame.labels:
        if label not in numbers:
            return _click(label)
    greatest = max(numbers, key=numbers.__getitem__)
    return _submit() if frame.context[0].startswith(f"{greatest}:") else _click(greatest)


def _guess(task, goal, frame, steps):
    if steps and steps[-1]["action"]["type"] == "fill":
        return _submit()
    lower, upper = 0, 9
    for step in steps:
        if step["action"]["type"] == "submit" and step["after"]["context"]:
            hint = step["after"]["context"][0]
            match = re.fullmatch(r"The number is (lower|higher) than ([0-9])\.", hint)
            if match is None:
                raise ValueError("Unrecognized MiniWoB number feedback")
            if match[1] == "higher":
                lower = max(lower, int(match[2]) + 1)
            else:
                upper = min(upper, int(match[2]) - 1)
    if lower > upper:
        raise ValueError("MiniWoB number feedback contradicts a prior observation")
    return {"type": "fill", "text": str((lower + upper) // 2)}


def _plot(task, goal, frame, steps):
    anchors = 1 if task == "circle-center" else 2
    if len(frame.context) > anchors:
        return _submit()
    points = [tuple(int(value) for value in marker.split(",")) for marker in frame.context]
    x, y = (round(sum(dimension) / anchors) for dimension in zip(*points, strict=True))
    return {"type": "mark", "x": x, "y": y}


def _drag_inside(task, goal, frame, steps):
    small, large = (tuple(map(float, box.split(","))) for box in frame.context)
    if (
        0 < small[0] - large[0] < large[2] - small[2]
        and 0 < small[1] - large[1] < large[3] - small[3]
    ):
        return _submit()
    return {"type": "drag", "direction": "inside"}


def _drag_shape(task, goal, frame, steps):
    noun = "circle" if task == "drag-circle" else "item"
    match = re.fullmatch(rf"Drag the {noun} (left|right|up|down) then press Submit\.", goal)
    if match is None:
        raise ValueError("Unrecognized direction for MiniWoB shape")
    x, y = map(float, frame.context[0].split(","))
    direction = match[1]
    offset = {"left": -x, "right": x, "up": -y, "down": y}[direction]
    return _submit() if offset > 0 else {"type": "drag", "direction": direction}


def _resize(task, goal, frame, steps):
    if steps:
        return _submit()
    match = re.fullmatch(
        r"Resize the textarea so that the (width|height) is (smaller|larger) than its initial size then press Submit\.",
        goal,
    )
    if match is None:
        raise ValueError("Unrecognized MiniWoB textarea resize goal")
    return {"type": "resize", "axis": match[1], "direction": match[2]}


def _scroll(task, goal, frame, steps):
    match = re.fullmatch(r"Scroll the textarea to the (bottom|top) of the text hit submit\.", goal)
    if match is None:
        raise ValueError("Unrecognized MiniWoB textarea scroll goal")
    current, maximum = map(float, frame.context[0].split(","))
    target = maximum if match[1] == "bottom" else 0
    if abs(target - current) <= 1:
        return _submit()
    return {"type": "scroll-edge", "direction": match[1]}


def _autocomplete(task, goal, frame, steps):
    match = re.fullmatch(
        r'Enter an item that starts with "(.+?)"(?: and ends with "(.+?)")?\.', goal
    )
    if match is None:
        raise ValueError("Unrecognized MiniWoB autocomplete goal")
    prefix, suffix = match[1], match[2] or ""
    if not steps:
        return {"type": "fill", "text": prefix}
    if steps[-1]["action"]["type"] == "click":
        return _submit()
    return next(
        (
            _click(label)
            for label in frame.labels
            if label.startswith(prefix) and label.endswith(suffix)
        ),
        None,
    )


WIDGET_REFERENCES = {
    "choose-date-easy": _calendar,
    "circle-center": _plot,
    "click-color": _clicked_label,
    "click-dialog-2": _clicked_label,
    "click-shades": _shade,
    "click-widget": _clicked_label,
    "drag-box": _drag_inside,
    "drag-circle": _drag_shape,
    "drag-single-shape": _drag_shape,
    "find-greatest": _cards,
    "find-midpoint": _plot,
    "guess-number": _guess,
    "resize-textarea": _resize,
    "scroll-text-2": _scroll,
    "use-autocomplete": _autocomplete,
    "use-autocomplete-nodelay": _autocomplete,
}
