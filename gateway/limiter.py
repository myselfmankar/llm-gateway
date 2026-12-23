from redis.asyncio import Redis

# Redis runs a script as one step, so parallel requests cannot take the same token.
TAKE_TOKEN = """
local rate, burst = tonumber(ARGV[1]), tonumber(ARGV[2])
local clock = redis.call('TIME')
local now = clock[1] + clock[2] / 1000000
local bucket = redis.call('HMGET', KEYS[1], 'tokens', 'updated')
local tokens = tonumber(bucket[1]) or burst
local updated = tonumber(bucket[2]) or now

tokens = math.min(burst, tokens + math.max(0, now - updated) * rate)
local wait = 0
if tokens >= 1 then
  tokens = tokens - 1
else
  wait = math.ceil((1 - tokens) / rate)
end
redis.call('HSET', KEYS[1], 'tokens', tokens, 'updated', now)
redis.call('EXPIRE', KEYS[1], math.ceil(burst / rate) + 1)
return wait
"""


class RateLimiter:
    def __init__(self, redis: Redis) -> None:
        self._take = redis.register_script(TAKE_TOKEN)

    async def take(self, team: str, per_minute: int, burst: int) -> int:
        """Return 0 if the request may go ahead, or the seconds to wait."""
        return int(await self._take(keys=[f"rate:{team}"], args=[per_minute / 60, burst]))
