import pytest

from service.dispatch import (
    RIDER_GEO_KEY,
    RIDER_LOCATION_TTL_SECONDS,
    _geo_candidates,
    online_rider_ids,
    update_rider_location,
)


class FakePipeline:
    def __init__(self):
        self.commands = []

    def geoadd(self, key, values):
        self.commands.append(("geoadd", key, values))
        return self

    def set(self, key, value, ex):
        self.commands.append(("set", key, value, ex))
        return self

    async def execute(self):
        return []


class FakeRedis:
    def __init__(self, members=None, heartbeats=None):
        self.members = members or []
        self.heartbeats = heartbeats or []
        self.geo_results = []
        self.pipeline_instance = FakePipeline()
        self.removed = []

    async def exists(self, _key):
        return 0

    def pipeline(self, transaction=True):
        return self.pipeline_instance

    async def zrange(self, _key, _start, _end):
        return self.members

    async def mget(self, _keys):
        return self.heartbeats

    async def zrem(self, key, *members):
        self.removed.append((key, members))

    async def geosearch(self, *_args, **_kwargs):
        return self.geo_results


@pytest.mark.asyncio
async def test_location_update_persists_geo_and_60_second_heartbeat():
    redis = FakeRedis()

    was_offline = await update_rider_location(redis, 7, 13.08, 80.27)

    assert was_offline is True
    assert redis.pipeline_instance.commands == [
        ("geoadd", RIDER_GEO_KEY, [80.27, 13.08, "7"]),
        ("set", "rider:location:7", "1", RIDER_LOCATION_TTL_SECONDS),
    ]


@pytest.mark.asyncio
async def test_online_rider_lookup_filters_and_cleans_expired_geo_members():
    redis = FakeRedis(members=["7", "8"], heartbeats=["1", None])

    assert await online_rider_ids(redis) == {7}
    assert redis.removed == [(RIDER_GEO_KEY, ("8",))]


@pytest.mark.asyncio
async def test_dispatch_search_returns_nearest_online_riders_only():
    redis = FakeRedis(heartbeats=["1", None])
    redis.geo_results = [("7", "0.2"), ("8", "0.5")]
    restaurant = type("RestaurantLocation", (), {"latitude": 13.08, "longitude": 80.27})()

    assert await _geo_candidates(redis, restaurant) == [7]
    assert redis.removed == [(RIDER_GEO_KEY, ("8",))]
