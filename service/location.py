import math
from redis.asyncio import Redis

RIDER_GEO_KEY = "riders:geo"
RIDER_ACTIVE_PREFIX = "rider:active:"
DEFAULT_SPEED_KMH = 25.0


def _active_key(rider_id: int) -> str:
    return f"{RIDER_ACTIVE_PREFIX}{rider_id}"


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    earth_radius_km = 6371.0
    d_lat = math.radians(lat2 - lat1)
    d_lng = math.radians(lng2 - lng1)
    a = (
        math.sin(d_lat / 2) ** 2
        + math.cos(math.radians(lat1))
        * math.cos(math.radians(lat2))
        * math.sin(d_lng / 2) ** 2
    )
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return earth_radius_km * c


def estimate_eta_minutes(distance_km: float, speed_kmh: float = DEFAULT_SPEED_KMH) -> int:
    if distance_km <= 0:
        return 1
    minutes = math.ceil((distance_km / max(speed_kmh, 1.0)) * 60)
    return max(1, minutes)


async def update_rider_location(
    redis: Redis,
    rider_id: int,
    lat: float,
    lng: float,
    ttl_seconds: int = 60,
) -> None:
    await redis.geoadd(RIDER_GEO_KEY, (float(lng), float(lat), str(rider_id)))
    await redis.setex(_active_key(rider_id), ttl_seconds, "1")


async def is_rider_online(redis: Redis, rider_id: int) -> bool:
    return bool(await redis.exists(_active_key(rider_id)))


async def get_nearest_online_riders(
    redis: Redis,
    lat: float,
    lng: float,
    radius_km: float = 10.0,
    count: int = 20,
) -> list[tuple[int, float]]:
    results = await redis.geosearch(
        name=RIDER_GEO_KEY,
        longitude=float(lng),
        latitude=float(lat),
        radius=radius_km,
        unit="km",
        sort="ASC",
        count=count,
        withdist=True,
    )
    online: list[tuple[int, float]] = []
    stale_members: list[str] = []
    for member, dist in results:
        member_str = str(member)
        if await redis.exists(f"{RIDER_ACTIVE_PREFIX}{member_str}"):
            try:
                online.append((int(member_str), float(dist)))
            except ValueError:
                continue
        else:
            stale_members.append(member_str)
    if stale_members:
        await redis.zrem(RIDER_GEO_KEY, *stale_members)
    return online
