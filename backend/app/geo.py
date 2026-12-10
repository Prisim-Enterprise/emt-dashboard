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
