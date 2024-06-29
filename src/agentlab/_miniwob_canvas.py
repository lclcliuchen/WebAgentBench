"""Count sides in the pinned MiniWoB regular-polygon canvas."""

from math import cos, hypot, sin, tau

_ANGLES = tuple(tau * index / 120 for index in range(120))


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
    if len(hull) < 3:
        raise ValueError("MiniWoB polygon canvas has a degenerate outline")

    # The support function of a regular n-gon repeats n times per turn.
    # The harmonic magnitude preserves that signature when the image is rotated or shifted.
    directions = [(cos(angle), sin(angle)) for angle in _ANGLES]
    support = [max(x * dx + y * dy for x, y in hull) for dx, dy in directions]

    def amplitude(sides):
        projections = zip(support, _ANGLES, strict=True)
        real = imaginary = 0.0
        for distance, angle in projections:
            real += distance * cos(sides * angle)
            imaginary += distance * sin(sides * angle)
        return hypot(real, imaginary)

    return max(range(3, 8), key=amplitude)
