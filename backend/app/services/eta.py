import math

from app.config import settings


def distance_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Straight-line distance between two points (haversine)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (
        math.sin((p2 - p1) / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lng2 - lng1) / 2) ** 2
    )
    return 2 * 6371 * math.asin(math.sqrt(a))


def travel_minutes(restaurant, address) -> int:
    """Assumed road distance at an assumed speed, rounded up. At least 1 minute."""
    km = distance_km(restaurant.lat, restaurant.lng, address.lat, address.lng)
    return max(1, math.ceil(km * settings.road_factor / settings.speed_kmh * 60))
