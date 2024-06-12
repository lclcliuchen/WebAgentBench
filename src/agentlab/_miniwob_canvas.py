"""Count corners in the pinned MiniWoB canvas outline."""

from math import hypot


def _cross(origin, a, b):
    return (a[0] - origin[0]) * (b[1] - origin[1]) - (a[1] - origin[1]) * (b[0] - origin[0])


def _half_hull(points):
    hull = []
    for point in points:
        while len(hull) >= 2 and _cross(hull[-2], hull[-1], point) <= 0:
            hull.pop()
        hull.append(point)
    return hull


def _polygon_sides(rows):
    points = sorted({(x, y) for y, left, right in rows for x in (left, right)})
    if len(points) < 3:
        raise ValueError("MiniWoB polygon canvas has no outline")
    hull = _half_hull(points)[:-1] + _half_hull(reversed(points))[:-1]
    while len(hull) > 3:
        distances = []
        for i, point in enumerate(hull):
            before, after = hull[i - 1], hull[(i + 1) % len(hull)]
            span = hypot(after[0] - before[0], after[1] - before[1])
            distances.append(abs(_cross(before, point, after)) / span)
        least = min(range(len(hull)), key=distances.__getitem__)
        if distances[least] >= 2.5:
            break
        hull.pop(least)
    if not 3 <= len(hull) <= 7:
        raise ValueError("MiniWoB polygon has an unexpected number of sides")
    return len(hull)
