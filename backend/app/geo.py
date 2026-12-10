import math

from .config import SPEED_KMH


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def eta_minutes(distance_km: float, responder_type: str) -> float:
    # 1.3 = rough road-network detour factor over straight-line distance.
    return round(distance_km * 1.3 / SPEED_KMH[responder_type] * 60, 1)


# ---------------------------------------------------------------- ward boundaries (pure Python, no geo libraries)

class BoundaryError(ValueError):
    pass


# Bengaluru bounding box, the same one the API uses for coordinates.
_LNG_RANGE = (77.30, 77.90)
_LAT_RANGE = (12.70, 13.25)


def _check_ring(ring: object) -> list[tuple[float, float]]:
    if not isinstance(ring, list) or len(ring) < 4:
        raise BoundaryError("each ring needs at least 4 points (the first point repeated at the end)")
    points: list[tuple[float, float]] = []
    for p in ring:
        if not isinstance(p, (list, tuple)) or len(p) < 2 or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in p[:2]):
            raise BoundaryError("every point must be [longitude, latitude]")
        lng, lat = float(p[0]), float(p[1])
        if not (_LNG_RANGE[0] <= lng <= _LNG_RANGE[1] and _LAT_RANGE[0] <= lat <= _LAT_RANGE[1]):
            raise BoundaryError(f"point [{lng}, {lat}] is outside Bengaluru; GeoJSON order is [longitude, latitude]")
        points.append((lng, lat))
    if points[0] != points[-1]:
        raise BoundaryError("a ring must be closed: the last point must equal the first")
    return points


def validate_boundary(geojson: object) -> dict:
    """Check a GeoJSON Polygon or MultiPolygon (or a Feature wrapping one) and return the bare geometry.
    Coordinates are [longitude, latitude], as GeoJSON requires. The first ring of a polygon is its outline,
    any further rings are holes."""
    if isinstance(geojson, dict) and geojson.get("type") == "Feature":
        geojson = geojson.get("geometry")
    if not isinstance(geojson, dict) or geojson.get("type") not in ("Polygon", "MultiPolygon"):
        raise BoundaryError("boundary must be a GeoJSON Polygon or MultiPolygon")
    coords = geojson.get("coordinates")
    polygons = [coords] if geojson["type"] == "Polygon" else coords
    if not isinstance(polygons, list) or not polygons:
        raise BoundaryError("boundary has no coordinates")
    for poly in polygons:
        if not isinstance(poly, list) or not poly:
            raise BoundaryError("a polygon needs at least one ring")
        for ring in poly:
            _check_ring(ring)
    return {"type": geojson["type"], "coordinates": coords}


def _in_ring(lng: float, lat: float, ring: list[tuple[float, float]]) -> bool:
    """Ray casting: count how many edges a ray going east from the point crosses. Odd means inside."""
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > lat) != (yj > lat) and lng < (xj - xi) * (lat - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def point_in_boundary(lat: float, lng: float, geometry: dict) -> bool:
    """True if the point is inside the Polygon / MultiPolygon (inside the outline and not in a hole)."""
    polygons = [geometry["coordinates"]] if geometry["type"] == "Polygon" else geometry["coordinates"]
    for poly in polygons:
        rings = [[(float(p[0]), float(p[1])) for p in ring] for ring in poly]
        if _in_ring(lng, lat, rings[0]) and not any(_in_ring(lng, lat, hole) for hole in rings[1:]):
            return True
    return False
