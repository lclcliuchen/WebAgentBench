"""Execute bounded pointer interactions on the declared local MiniWoB controls."""

from ._miniwob_views import _scroll_state
from .browser import _remaining, _TaskError


def _pointer_drag(page, source, destination):
    page.mouse.move(*source)
    page.mouse.down()
    try:
        page.mouse.move(*destination, steps=12)
    finally:
        page.mouse.up()


def _center(box):
    return (box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)


def _box(control, deadline):
    box = control.bounding_box(timeout=_remaining(deadline))
    if box is None or box["width"] <= 0 or box["height"] <= 0:
        raise _TaskError("changed_controls")
    return box


def _perform_gesture(page, spec, action, deadline):
    control = page.locator(spec.pointer)
    box = _box(control, deadline)
    source = _center(box)
    if action.kind == "mark":
        # The pinned plots use page X and page Y minus the fixed query height.
        x, y = action.point[0] - box["x"], action.point[1] + 50 - box["y"]
        if not 0 <= x < box["width"] or not 0 <= y < box["height"]:
            raise _TaskError("changed_controls")
        control.click(position={"x": x, "y": y}, timeout=_remaining(deadline))
        return
    if action.kind == "scroll-edge":
        page.mouse.move(*source)
        page.mouse.wheel(0, -2400 if action.value == "top" else 2400)
        while True:
            current, maximum = _scroll_state(control, deadline)
            target = 0 if action.value == "top" else maximum
            if abs(current - target) <= 1:
                break
            page.wait_for_timeout(min(10, _remaining(deadline)))
        return
    if action.kind == "resize":
        movement = 14 if action.value == "larger" else -14
        delta = (movement, 0) if action.axis == "width" else (0, movement)
        _pointer_drag(page, source, (source[0] + delta[0], source[1] + delta[1]))
        return
    if action.value == "inside":
        destination = _center(_box(page.locator("#draggableLarge"), deadline))
    else:
        dx, dy = {"left": (-20, 0), "right": (20, 0), "up": (0, -20), "down": (0, 20)}[action.value]
        destination = (source[0] + dx, source[1] + dy)
    _pointer_drag(page, source, destination)
