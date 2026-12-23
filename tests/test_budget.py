import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from redis.asyncio import Redis

from gateway.budget import Budget, BudgetExceeded, Reservation, current_windows
from gateway.config import BudgetLimits

HOUR = 3600


class Clock:
    now = datetime(2026, 3, 11, 12, tzinfo=UTC).timestamp()  # a Wednesday

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def budget(redis: Redis, clock: Clock) -> Budget:
    return Budget(redis, hold_seconds=600, clock=clock)


@pytest.fixture
def team() -> str:
    return f"team-{uuid4().hex}"


def limits(**dollars: float) -> BudgetLimits:
    return BudgetLimits.model_validate(dollars)


async def spend(budget: Budget, team: str, limit: BudgetLimits, micro_usd: int) -> None:
    reservation = await budget.reserve(team, limit, micro_usd)
    assert await budget.settle(reservation, micro_usd)


@pytest.mark.parametrize(
    ("now", "five_hour_end", "week_end", "month_end"),
    [
        ("2026-03-11T12:00", "2026-03-11T14:00", "2026-03-16T00:00", "2026-04-01T00:00"),
        ("2026-12-31T23:59", "2027-01-01T03:00", "2027-01-04T00:00", "2027-01-01T00:00"),
    ],
)
def test_windows_end_on_utc_boundaries(
    now: str, five_hour_end: str, week_end: str, month_end: str
) -> None:
    moment = datetime.fromisoformat(now).replace(tzinfo=UTC).timestamp()
    windows = current_windows("t", limits(five_hour=1, weekly=1, monthly=1), moment)
    ends = [datetime.fromtimestamp(w.ends_at, UTC).strftime("%Y-%m-%dT%H:%M") for w in windows]
    assert [w.name for w in windows] == ["5-hour", "weekly", "monthly"]
    assert ends[1:] == [week_end, month_end]
    assert windows[0].ends_at % (5 * HOUR) == 0
    assert moment < windows[0].ends_at <= moment + 5 * HOUR


async def test_parallel_reservations_never_exceed_the_limit(budget: Budget, team: str) -> None:
    limit = limits(monthly=0.001)
    results = await asyncio.gather(
        *(budget.reserve(team, limit, 300) for _ in range(50)), return_exceptions=True
    )
    assert sum(isinstance(r, Reservation) for r in results) == 3
    assert sum(isinstance(r, BudgetExceeded) for r in results) == 47


async def test_settling_returns_the_unused_part(budget: Budget, team: str) -> None:
    limit = limits(monthly=0.001)
    reservation = await budget.reserve(team, limit, 1000)
    with pytest.raises(BudgetExceeded):
        await budget.reserve(team, limit, 1)
    await budget.settle(reservation, 400)
    await budget.reserve(team, limit, 600)
    with pytest.raises(BudgetExceeded):
        await budget.reserve(team, limit, 1)


async def test_short_window_resets_while_longer_ones_keep_counting(
    budget: Budget, team: str, clock: Clock
) -> None:
    limit = limits(five_hour=0.001, weekly=0.0015, monthly=1)
    await spend(budget, team, limit, 1000)
    with pytest.raises(BudgetExceeded) as error:
        await budget.reserve(team, limit, 100)
    assert error.value.window == "5-hour"

    clock.now += 5 * HOUR
    await spend(budget, team, limit, 500)
    with pytest.raises(BudgetExceeded) as error:
        await budget.reserve(team, limit, 100)
    assert error.value.window == "weekly"

    clock.now += 7 * 24 * HOUR
    await spend(budget, team, limit, 100)


async def test_rejection_holds_nothing_in_the_other_windows(budget: Budget, team: str) -> None:
    for _ in range(5):
        with pytest.raises(BudgetExceeded):
            await budget.reserve(team, limits(five_hour=1, monthly=0.0001), 500)
    await budget.reserve(team, limits(five_hour=0.0005), 500)


async def test_late_settlement_charges_the_window_it_started_in(
    budget: Budget, team: str, clock: Clock
) -> None:
    limit = limits(five_hour=0.001)
    reservation = await budget.reserve(team, limit, 1000)
    clock.now += 5 * HOUR
    await budget.settle(reservation, 1000)
    await budget.reserve(team, limit, 1000)


async def test_hold_left_by_a_crash_expires(budget: Budget, team: str, clock: Clock) -> None:
    limit = limits(monthly=0.001)
    await budget.reserve(team, limit, 1000)
    clock.now += 599
    with pytest.raises(BudgetExceeded):
        await budget.reserve(team, limit, 1000)
    clock.now += 1
    await budget.reserve(team, limit, 1000)


async def test_budget_keys_expire(budget: Budget, team: str, redis: Redis) -> None:
    await spend(budget, team, limits(five_hour=1, weekly=1, monthly=1), 10)
    keys = [key async for key in redis.scan_iter(f"budget:{team}:*")]
    assert len(keys) == 3
    assert all([await redis.ttl(key) > 0 for key in keys])


async def test_failed_settlement_is_reported_not_raised(team: str) -> None:
    async with Redis.from_url("redis://127.0.0.1:1") as dead:
        reservation = Reservation("id", current_windows(team, limits(monthly=1), 0))
        assert await Budget(dead, hold_seconds=600).settle(reservation, 1) is False
