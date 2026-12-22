import asyncio
import os
from uuid import UUID, uuid4

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://user:pass@localhost/test")

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError

from App.rider.router import register_rider
from App.rider.schemas.schemas import RiderCreate


class UniqueViolation:
    sqlstate = "23505"


class ConcurrentRiderDatabase:
    def __init__(self):
        self.lookup_count = 0
        self.lookups_complete = asyncio.Event()
        self.lock = asyncio.Lock()
        self.riders = set()
        self.next_id = 1

    def session(self):
        return ConcurrentRiderSession(self)


class ConcurrentRiderSession:
    def __init__(self, database):
        self.database = database
        self.rider = None
        self.last_statement = None
        self.refreshed_rider = None

    async def scalar(self, statement):
        self.last_statement = statement
        self.database.lookup_count += 1
        if self.database.lookup_count == 2:
            self.database.lookups_complete.set()
        await self.database.lookups_complete.wait()
        return None

    def add(self, rider):
        self.rider = rider

    async def commit(self):
        async with self.database.lock:
            if any(
                email == self.rider.email or phone == self.rider.phone
                for email, phone in self.database.riders
            ):
                raise IntegrityError("insert rider", {}, UniqueViolation())

            self.database.riders.add((self.rider.email, self.rider.phone))
            self.rider.id = self.database.next_id
            self.rider.public_id = uuid4()
            self.database.next_id += 1

    async def rollback(self):
        pass

    async def refresh(self, rider):
        self.refreshed_rider = rider


def test_concurrent_duplicate_rider_registration_returns_conflict():
    async def run_registrations():
        database = ConcurrentRiderDatabase()
        payload = RiderCreate(
            name="Courier",
            email="rider@example.com",
            phone="12345678",
            password="secret1",
            vehicle_type="Bike",
        )

        results = await asyncio.gather(
            register_rider(payload, database.session()),
            register_rider(payload, database.session()),
            return_exceptions=True,
        )

        assert sum(isinstance(result, dict) for result in results) == 1
        success = next(result for result in results if isinstance(result, dict))
        assert isinstance(success["public_id"], UUID)
        conflicts = [result for result in results if isinstance(result, HTTPException)]
        assert len(conflicts) == 1
        assert conflicts[0].status_code == 409
        assert database.lookup_count == 2
        assert len(database.riders) == 1

    asyncio.run(run_registrations())
