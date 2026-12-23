import logging
import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from redis.asyncio import Redis
from redis.exceptions import RedisError

from gateway.config import BudgetLimits

logger = logging.getLogger(__name__)

FIVE_HOURS = 5 * 3600

# Each window is one hash: 'spent', plus one 'expiry:amount' field per running request.
# Every window is checked before any is changed, so a rejected request holds nothing.
RESERVE = """
local id, amount = ARGV[1], tonumber(ARGV[2])
local now, hold_until = tonumber(ARGV[3]), ARGV[4]
local blocked = 0
for i, key in ipairs(KEYS) do
  local total = 0
  local fields = redis.call('HGETALL', key)
  for f = 1, #fields, 2 do
    local name, value = fields[f], fields[f + 1]
    if name == 'spent' then
      total = total + tonumber(value)
    else
      local expiry, held = value:match('(.+):(.+)')
      if tonumber(expiry) <= now then
        redis.call('HDEL', key, name)
      else
        total = total + tonumber(held)
      end
    end
  end
  if total + amount > tonumber(ARGV[3 + 2 * i]) then blocked = i end
end
if blocked > 0 then return blocked end
for i, key in ipairs(KEYS) do
  redis.call('HSET', key, id, hold_until .. ':' .. ARGV[2])
  redis.call('EXPIRE', key, ARGV[4 + 2 * i])
end
return 0
"""

SETTLE = """
for i, key in ipairs(KEYS) do
  redis.call('HDEL', key, ARGV[1])
  redis.call('HINCRBY', key, 'spent', ARGV[2])
  redis.call('EXPIRE', key, ARGV[2 + i])
end
"""


@dataclass(frozen=True)
class Window:
    name: str
    key: str
    limit: int
    ends_at: float


@dataclass(frozen=True)
class Reservation:
    id: str
    windows: list[Window]


class BudgetExceeded(Exception):
    def __init__(self, window: str, resets_in: int) -> None:
        super().__init__(window)
        self.window = window
        self.resets_in = resets_in


def current_windows(team: str, limits: BudgetLimits, now: float) -> list[Window]:
    """List the team's budget windows, shortest first, on fixed UTC boundaries."""
    today = datetime.fromtimestamp(now, UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    block_start = now - now % FIVE_HOURS
    week_start = today - timedelta(days=today.weekday())
    month_start = today.replace(day=1)
    next_month = (month_start + timedelta(days=32)).replace(day=1)
    spans = [
        ("5-hour", limits.five_hour, block_start, block_start + FIVE_HOURS),
        (
            "weekly",
            limits.weekly,
            week_start.timestamp(),
            (week_start + timedelta(days=7)).timestamp(),
        ),
        ("monthly", limits.monthly, month_start.timestamp(), next_month.timestamp()),
    ]
    return [
        Window(name, f"budget:{team}:{name}:{int(start)}", round(usd * 1_000_000), end)
        for name, usd, start, end in spans
        if usd is not None
    ]


class Budget:
    """Tracks spending in whole micro-dollars (a millionth of a dollar)."""

    def __init__(
        self, redis: Redis, hold_seconds: int, clock: Callable[[], float] = time.time
    ) -> None:
        self._reserve = redis.register_script(RESERVE)
        self._settle = redis.register_script(SETTLE)
        self._hold_seconds = hold_seconds
        self._clock = clock

    async def reserve(self, team: str, limits: BudgetLimits, amount: int) -> Reservation:
        now = self._clock()
        reservation = Reservation(uuid4().hex, current_windows(team, limits, now))
        windows = reservation.windows
        args: list[str | int | float] = [reservation.id, amount, now, now + self._hold_seconds]
        for window in windows:
            args += [window.limit, self._key_ttl(window, now)]
        blocked = int(await self._reserve(keys=[w.key for w in windows], args=args))
        if blocked:
            window = windows[blocked - 1]
            raise BudgetExceeded(window.name, math.ceil(window.ends_at - now))
        return reservation

    async def settle(self, reservation: Reservation, cost: int) -> bool:
        now = self._clock()
        windows = reservation.windows
        args = [reservation.id, cost, *(self._key_ttl(w, now) for w in windows)]
        try:
            await self._settle(keys=[w.key for w in windows], args=args)
        except RedisError:
            logger.exception("Could not settle %s micro-dollars for %s", cost, reservation)
            return False
        return True

    def _key_ttl(self, window: Window, now: float) -> int:
        # Keys outlive their window so that requests still running at the reset can settle.
        return max(0, math.ceil(window.ends_at - now)) + self._hold_seconds
