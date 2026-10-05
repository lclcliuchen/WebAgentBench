"""Execute bounded pointer interactions on the declared local MiniWoB controls."""

import re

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


def _plot_origin(control, deadline):
    return control.evaluate(
        """svg => {
            const {a, d, e, f} = svg.getScreenCTM();
            return a === 1 && d === 1 ? [e, f, svg.clientWidth, svg.clientHeight] : null;
        }""",
        timeout=_remaining(deadline),
    )


def _draw_stroke(page, control, action, deadline):
    plot = _plot_origin(control, deadline)
    if plot is None:
        raise _TaskError("changed_controls")
    left, top, width, height = plot
    if any(not 0 < x < width or not 0 < y < height for x, y in action.stroke):
        raise _TaskError("changed_controls")
    points = [(left + x, top + y) for x, y in action.stroke]
    page.mouse.move(*points[0])
    page.mouse.down()
    try:
        for point in points[1:]:
            _remaining(deadline)
            page.mouse.move(*point)
    finally:
        page.mouse.up()


def _place_shape(page, spec, action, position, deadline):
    control = page.locator(spec.labels).nth(position)
    target = control.evaluate(
        """shape => {
            const svg = shape.ownerSVGElement;
            const bounds = shape.getBoundingClientRect();
            for (const [x, y] of [[.5,.5], [.5,.75], [.25,.7], [.75,.7], [.5,.25]]) {
                const point = [bounds.x + x * bounds.width, bounds.y + y * bounds.height];
                if (document.elementFromPoint(...point) !== shape) continue;
                const {e, f} = svg.getScreenCTM();
                const correction = {rect: 0, circle: .1, polygon: -.1}[shape.localName];
                return [point, e, f, correction * shape.getBBox().width];
            }
            return null;
        }""",
        timeout=_remaining(deadline),
    )
    if target is None:
        raise _TaskError("changed_controls")
    source, left, top, adjustment = target
    x, y = action.point
    _pointer_drag(page, source, (left + x + adjustment, top + y + adjustment))


def _select_calendar_slots(page, action, deadline):
    start, end = action.order
    slots = page.locator("#area .half-hour")
    if slots.count() != 48 or page.locator("#newEvent").count():
        raise _TaskError("changed_controls")
    first, last = slots.nth(start), slots.nth(end)
    first.evaluate(
        "slot => slot.scrollIntoView({block: 'center', behavior: 'instant'})",
        timeout=_remaining(deadline),
    )
    origin, target = _box(first, deadline), _box(last, deadline)
    x = origin["x"] + origin["width"] - 3
    page.mouse.move(x, _center(origin)[1])
    page.mouse.down()
    try:
        # Keep the pointer outside the draft overlay while extending the selection.
        page.mouse.move(x - 1, _center(target)[1])
        draft = _box(page.locator("#newEvent"), deadline)
        page.mouse.move(*_center(draft))
    finally:
        page.mouse.up()
    page.locator("#create-event").wait_for(state="visible", timeout=_remaining(deadline))


def _turn_cube(page, control, movement, deadline):
    center = _center(_box(control, deadline))
    dx, dy = movement
    cube = control.locator(".cube")
    page.mouse.move(*center)
    page.wait_for_timeout(min(42, _remaining(deadline)))
    before = cube.get_attribute("style", timeout=_remaining(deadline))
    page.mouse.down()
    try:
        page.mouse.move(center[0] + dx, center[1] + dy)
        for _ in range(8):
            if cube.get_attribute("style", timeout=_remaining(deadline)) != before:
                break
            page.wait_for_timeout(min(6, _remaining(deadline)))
    finally:
        page.mouse.up()
    unchanged = 0
    previous = before
    while unchanged < 3:
        page.wait_for_timeout(min(23, _remaining(deadline)))
        current = cube.get_attribute("style", timeout=_remaining(deadline))
        unchanged = unchanged + 1 if current == previous else 0
        previous = current
    if previous == before:
        raise _TaskError("changed_controls")


def _cube_movement(face, pitch, yaw):
    if face in (1, 6):
        target, current, axis, sign = (264 if face == 1 else 88), pitch, 1, -1
    elif 46 <= pitch <= 130 or 220 <= pitch <= 308:
        target, current, axis, sign = (180 if 90 < pitch < 270 else 0), pitch, 1, -1
    elif 90 < pitch < 270:
        target, current, axis, sign = (0, 177, 86, 0, 269)[face - 1], yaw, 0, -1
    else:
        target, current, axis, sign = (0, 0, 269, 177, 86)[face - 1], yaw, 0, 1
    delta = (target - current + 180) % 360 - 180
    amount = min(50, max(7, round(abs(delta) / 2.7))) * sign
    amount = amount if delta >= 0 else -amount
    return (amount, 0) if axis == 0 else (0, amount)


def _orient_cube(page, control, face, deadline):
    active = control.locator(".cube-image.active")
    cube = control.locator(".cube")
    while not cube.get_attribute("style", timeout=_remaining(deadline)):
        page.wait_for_timeout(min(20, _remaining(deadline)))
    for _ in range(8):
        if active.text_content(timeout=_remaining(deadline)) == str(face):
            return
        style = cube.get_attribute("style", timeout=_remaining(deadline)) or ""
        angles = re.search(r"rotateX\((-?[\d.]+)deg\) rotateY\((-?[\d.]+)deg\)", style)
        if angles is None:
            raise _TaskError("changed_controls")
        pitch, yaw = (float(angle) % 360 for angle in angles.groups())
        _turn_cube(page, control, _cube_movement(face, pitch, yaw), deadline)
    if active.text_content(timeout=_remaining(deadline)) != str(face):
        raise _TaskError("changed_controls")


def _perform_gesture(page, spec, action, deadline):
    if action.kind == "slot-range":
        _select_calendar_slots(page, action, deadline)
        return
    control = page.locator(spec.pointer)
    if action.kind == "orient":
        _orient_cube(page, control, action.number, deadline)
        return
    if action.kind == "stroke":
        _draw_stroke(page, control, action, deadline)
        return
    box = _box(control, deadline)
    source = _center(box)
    if action.kind in ("mark", "probe", "point-click"):
        # The pinned plots use page X and page Y minus the fixed query height.
        x, y = action.point[0] - box["x"], action.point[1] + 50 - box["y"]
        if not 0 <= x < box["width"] or not 0 <= y < box["height"]:
            raise _TaskError("changed_controls")
        if action.kind == "mark":
            control.click(position={"x": x, "y": y}, timeout=_remaining(deadline))
        elif action.kind == "probe":
            page.mouse.move(action.point[0], action.point[1] + 50)
        else:
            page.mouse.click(action.point[0], action.point[1] + 50)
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
