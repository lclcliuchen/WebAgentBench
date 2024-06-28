"""Decide and check bounded pointer actions from visible fixture geometry."""

import re
from dataclasses import dataclass
from math import cos, hypot, isfinite, pi, sin

_ANGLE_ANCHORS = {"bisect-angle": 3, "right-angle": 2}
_SHAPES = {"rect": "rectangles", "circle": "circles", "polygon": "triangles"}
_COLORS = {"red", "green", "blue", "aqua", "black", "magenta", "yellow"}
_DRAW_LIMIT = (148, 108)
_TRANSFER_LIMIT = (157, 127)
_STROKE_MAX_POINTS = 37


def _local_point(point, limit):
    if (
        not isinstance(point, list)
        or len(point) != 2
        or any(
            type(value) is not int or not 2 <= value <= maximum
            for value, maximum in zip(point, limit, strict=True)
        )
    ):
        raise ValueError("MiniWoB pointer coordinates must lie inside the local plot")
    return tuple(point)


def _stroke_points(points):
    if not isinstance(points, list) or not 2 <= len(points) <= _STROKE_MAX_POINTS:
        raise ValueError("MiniWoB stroke needs a bounded sequence of 2 to 37 points")
    result = tuple(_local_point(point, _DRAW_LIMIT) for point in points)
    if any(first == second for first, second in zip(result, result[1:])):
        raise ValueError("MiniWoB stroke points must move the pointer")
    return result


def _coordinates(text, count):
    values = tuple(float(part) for part in text.split(","))
    if len(values) != count or any(not isfinite(value) or abs(value) > 320 for value in values):
        raise ValueError("Invalid MiniWoB spatial coordinates")
    return values


@dataclass(frozen=True)
class _Rectangle:
    x: float
    y: float
    width: float
    height: float

    @classmethod
    def parse(cls, encoded):
        box = cls(*_coordinates(encoded, 4))
        if not 0 < box.width <= 160 or not 0 < box.height <= 160:
            raise ValueError("Invalid MiniWoB rectangle dimensions")
        return box

    @property
    def center(self):
        return self.x + self.width / 2, self.y + self.height / 2

    def contains(self, point):
        x, y = point
        return self.x < x < self.x + self.width and self.y < y < self.y + self.height

    def intersection(self, other):
        dx = min(self.x + self.width, other.x + other.width) - max(self.x, other.x)
        dy = min(self.y + self.height, other.y + other.height) - max(self.y, other.y)
        return max(0, dx) * max(0, dy)


@dataclass(frozen=True)
class _Shape:
    kind: str
    color: str
    box: _Rectangle

    @classmethod
    def parse(cls, text):
        kind, color, rectangle = text.split(":")
        if kind not in _SHAPES or color not in _COLORS:
            raise ValueError("Invalid MiniWoB movable shape")
        return cls(kind, color, _Rectangle.parse(rectangle))


def _transfer_view(context, labels):
    boundary = len(labels)
    if labels != tuple(f"Shape {index + 1}" for index in range(boundary)):
        raise ValueError("MiniWoB shape labels disagree with the plot")
    shapes = tuple(_Shape.parse(item) for item in context[:boundary])
    box_rows = context[boundary:]
    if any(not item.startswith("box:") for item in box_rows):
        raise ValueError("MiniWoB transfer observations must identify their boxes")
    boxes = tuple(_Rectangle.parse(item.removeprefix("box:")) for item in box_rows)
    if len(shapes) != boundary or (len(shapes), len(boxes)) not in ((4, 1), (5, 2)):
        raise ValueError("Invalid MiniWoB shape and box counts")
    if len(boxes) == 2 and boxes[0].x >= boxes[1].x:
        raise ValueError("MiniWoB transfer boxes must be ordered left to right")
    return shapes, boxes


def _drawing_path(text):
    if not re.fullmatch(r"M[0-9.,LC -]{3,4095}:[0-9., -]{7,100}", text):
        raise ValueError("Invalid MiniWoB rendered drawing path")
    path, bounds = text.split(":")
    # The D3 path uses M, L and C. Each preserves the coordinate-pair order.
    points = re.findall(r"(-?[0-9]+(?:\.[0-9]+)?),(-?[0-9]+(?:\.[0-9]+)?)", path)
    if len(points) < 2:
        raise ValueError("MiniWoB path must contain a rendered movement")
    return tuple(map(float, points[-1])), _coordinates(bounds, 4)


def _validate_spatial_frame(mode, context, labels):
    if mode == "transfers":
        _transfer_view(context, labels)
    elif mode == "drawing":
        cx, cy = _coordinates(context[0], 2)
        if not 0 < cx < 150 or not 0 < cy < 110:
            raise ValueError("MiniWoB drawing anchor is outside the plot")
        if len(context) == 2:
            _drawing_path(context[1])


def _unit(vector):
    length = hypot(*vector)
    if length == 0:
        raise ValueError("MiniWoB angle anchors must differ")
    return tuple(value / length for value in vector)


def _lattice_point(origin, directions):
    candidates = []
    for dx, dy in directions:
        for distance in range(8, 180):
            x, y = round(origin[0] + dx * distance), round(origin[1] + dy * distance)
            # The submit button overlaps the bottom of both pinned angle plots.
            if not 2 <= x <= 149 or not 2 <= y <= 127:
                continue
            vx, vy = x - origin[0], y - origin[1]
            alignment = (vx * dx + vy * dy) / hypot(vx, vy)
            candidates.append((alignment, distance, x, y))
    if not candidates:
        raise ValueError("MiniWoB angle has no bounded visible ray")
    return max(candidates)[2:]


def _angle_reference(task, goal, frame):
    anchors = _ANGLE_ANCHORS[task]
    if len(frame.context) > anchors:
        return {"type": "submit"}
    points = [_coordinates(point, 2) for point in frame.context]
    vertex = points[0] if anchors == 3 else points[1]
    ends = points[1:] if anchors == 3 else points[:1]
    vectors = [_unit((x - vertex[0], y - vertex[1])) for x, y in ends]
    dx, dy = vectors[0]
    directions = [(-dy, dx), (dy, -dx)]
    if anchors == 3:
        bisector = tuple(map(sum, zip(*vectors, strict=True)))
        if hypot(*bisector) > 1e-8:
            directions = [_unit(bisector)]
    else:
        # The visible vertex radius is half a pixel wider than the drawn marker.
        vertex = (vertex[0] - 0.5, vertex[1] - 0.5)
    x, y = _lattice_point(vertex, directions)
    return {"type": "mark", "x": x, "y": y}


def _drawing_reference(task, goal, frame):
    if len(frame.context) == 2:
        return {"type": "submit"}
    x, y = _coordinates(frame.context[0], 2)
    if task == "draw-circle":
        radius = min(24, x - 3, y - 3, _DRAW_LIMIT[0] - x, _DRAW_LIMIT[1] - y)
        points = [
            [round(x + radius * cos(index * pi / 12)), round(y + radius * sin(index * pi / 12))]
            for index in range(25)
        ]
    else:
        orientation = re.fullmatch(r"Draw a (horizontal|vertical) line .+", goal)
        if not orientation:
            raise ValueError("Unrecognized MiniWoB line orientation")
        horizontal = orientation[1] == "horizontal"
        center, fixed = (x, y) if horizontal else (y, x)
        limit = _DRAW_LIMIT[0 if horizontal else 1]
        axis = range(max(2, round(center) - 20), min(limit, round(center) + 20) + 1, 4)
        points = [[point, round(fixed)] if horizontal else [round(fixed), point] for point in axis]
    return {"type": "stroke", "points": points}


def _grid_reference(task, goal, frame):
    match = re.fullmatch(r"Drag (.+?) (to the .+|(?:up|down|left|right) by one)\.", goal)
    if not match or match[1] not in frame.labels:
        raise ValueError("Unrecognized MiniWoB grid movement")
    source = frame.labels.index(match[1])
    absolute = (
        "top left",
        "top center",
        "top right",
        "center left",
        "center",
        "center right",
        "bottom left",
        "bottom center",
        "bottom right",
    )
    relative = {"up": -3, "down": 3, "left": -1, "right": 1}
    destination = (
        absolute.index(match[2].removeprefix("to the "))
        if match[2].startswith("to the ")
        else source + relative[match[2].removesuffix(" by one")]
    )
    return {"type": "reorder", "source": source, "destination": destination}


def _drop_point(shape, box, occupied):
    width, height = shape.box.width, shape.box.height
    left, top = round(box.x + width / 2 + 3), round(box.y + height / 2 + 3)
    right = min(_TRANSFER_LIMIT[0], round(box.x + box.width - width / 2 - 3))
    bottom = min(_TRANSFER_LIMIT[1], round(box.y + box.height - height / 2 - 3))
    choices = []
    for y in range(top, bottom + 1, 3):
        for x in range(left, right + 1, 3):
            footprint = _Rectangle(x - width / 2, y - height / 2, width, height)
            overlap = sum(footprint.intersection(other) for other in occupied)
            choices.append((overlap, y, x))
    if not choices:
        raise ValueError("MiniWoB box cannot fit the observed shape")
    _, y, x = min(choices)
    return x, y


def _transfer_reference(task, goal, frame):
    match = re.fullmatch(
        r"Drag all (?:([a-z]+) shapes|([a-z]+)) into the (black box|left box, and everything else into the right box)\.",
        goal,
    )
    if not match:
        raise ValueError("Unrecognized MiniWoB shape transfer")
    shapes, boxes = _transfer_view(frame.context, frame.labels)
    for index, shape in enumerate(shapes):
        matches = shape.color == match[1] if match[1] else _SHAPES[shape.kind] == match[2]
        if not matches and len(boxes) == 1:
            continue
        box = boxes[0 if matches else 1]
        if not box.contains((shape.box.x, shape.box.y)):
            x, y = _drop_point(
                shape, box, [item.box for i, item in enumerate(shapes) if i != index]
            )
            return {"type": "place", "label": frame.labels[index], "x": x, "y": y}
    return {"type": "submit"}


def _verify_spatial_transition(mode, frame, action, observed):
    if mode == "drawing" and action.kind == "stroke":
        if len(observed.context) != 2 or observed.context[0] != frame.context[0]:
            raise ValueError("MiniWoB trace did not record a drawing with the same anchor")
        end, bounds = _drawing_path(observed.context[1])
        xs, ys = zip(*action.stroke, strict=True)
        x, y, width, height = bounds
        if (
            end != action.stroke[-1]
            or not min(xs) - 1 <= x <= x + width <= max(xs) + 1
            or not min(ys) - 1 <= y <= y + height <= max(ys) + 1
        ):
            raise ValueError("MiniWoB rendered path differs from the requested stroke")
        return True
    if mode == "transfers" and action.kind == "place":
        before, old_boxes = _transfer_view(frame.context, frame.labels)
        after, new_boxes = _transfer_view(observed.context, observed.labels)
        index = frame.labels.index(action.value)
        prior, moved = before[index], after[index]
        if (
            new_boxes != old_boxes
            or before[:index] != after[:index]
            or before[index + 1 :] != after[index + 1 :]
            or (prior.kind, prior.color, prior.box.width, prior.box.height)
            != (moved.kind, moved.color, moved.box.width, moved.box.height)
            or any(abs(a - b) > 1 for a, b in zip(moved.box.center, action.point, strict=True))
        ):
            raise ValueError("MiniWoB trace did not place the requested shape at its destination")
        return True
    return False


SPATIAL_REFERENCES = {
    "bisect-angle": _angle_reference,
    "drag-items-grid": _grid_reference,
    "drag-shapes": _transfer_reference,
    "drag-shapes-2": _transfer_reference,
    "draw-circle": _drawing_reference,
    "draw-line": _drawing_reference,
    "right-angle": _angle_reference,
}
