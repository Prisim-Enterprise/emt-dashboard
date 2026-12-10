"""Pure-Python point-in-polygon and GeoJSON validation (no HTTP involved: these are plain functions)."""

import pytest

from app.geo import BoundaryError, point_in_boundary, validate_boundary

L = [[[77.0 + 0.58, 12.92], [77.0 + 0.60, 12.92], [77.0 + 0.60, 12.96], [77.0 + 0.58, 12.96], [77.0 + 0.58, 12.92]]]
CONCAVE = {"type": "Polygon", "coordinates": [[  # an 'L' shape: the notch top-right is outside
    [77.58, 12.92], [77.62, 12.92], [77.62, 12.94], [77.60, 12.94], [77.60, 12.96], [77.58, 12.96], [77.58, 12.92]]]}


def test_inside_outside_and_concave_shapes():
    box = validate_boundary({"type": "Polygon", "coordinates": L})
    assert point_in_boundary(12.94, 77.59, box)
    assert not point_in_boundary(12.94, 77.61, box)
    assert not point_in_boundary(12.90, 77.59, box)
    assert point_in_boundary(12.93, 77.61, CONCAVE)          # the lower arm of the L
    assert point_in_boundary(12.95, 77.59, CONCAVE)          # the upright
    assert not point_in_boundary(12.95, 77.61, CONCAVE)      # the notch


def test_holes_and_multipolygons():
    outline = [[77.58, 12.92], [77.62, 12.92], [77.62, 12.96], [77.58, 12.96], [77.58, 12.92]]
    hole = [[77.59, 12.93], [77.61, 12.93], [77.61, 12.95], [77.59, 12.95], [77.59, 12.93]]
    donut = validate_boundary({"type": "Polygon", "coordinates": [outline, hole]})
    assert point_in_boundary(12.925, 77.585, donut) and not point_in_boundary(12.94, 77.60, donut)
    far = [[77.70, 12.80], [77.72, 12.80], [77.72, 12.82], [77.70, 12.82], [77.70, 12.80]]
    multi = validate_boundary({"type": "MultiPolygon", "coordinates": [[outline], [far]]})
    assert point_in_boundary(12.94, 77.60, multi) and point_in_boundary(12.81, 77.71, multi)
    assert not point_in_boundary(12.85, 77.65, multi)


@pytest.mark.parametrize("bad", [
    None, "polygon", {"type": "LineString", "coordinates": []}, {"type": "Polygon"}, {"type": "Polygon", "coordinates": []},
    {"type": "Polygon", "coordinates": [[[77.58, 12.92], [77.6, 12.92], [77.6, 12.96]]]},                       # too few points
    {"type": "Polygon", "coordinates": [[[77.58, 12.92], [77.6, 12.92], [77.6, 12.96], [77.58, 12.96]]]},       # not closed
    {"type": "Polygon", "coordinates": [[[1, 2], [3, 4], [5, 6], [1, 2]]]},                                      # outside the city
    {"type": "Polygon", "coordinates": [[[77.58, True], [77.6, 12.92], [77.6, 12.96], [77.58, True]]]},          # booleans aren't numbers
])
def test_invalid_boundaries_raise(bad):
    with pytest.raises(BoundaryError):
        validate_boundary(bad)
