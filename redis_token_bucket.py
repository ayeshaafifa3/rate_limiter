from redis.asyncio import Redis


_TOKEN_BUCKET_SCRIPT = """
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local refill_rate = tonumber(ARGV[2])
local cost = tonumber(ARGV[3])

local redis_time = redis.call("TIME")
local now = tonumber(redis_time[1]) + tonumber(redis_time[2]) / 1000000

local token_raw = redis.call("HGET", key, "tokens")
local updated_raw = redis.call("HGET", key, "updated_at")
local tokens
local updated_at

if not token_raw and not updated_raw then
    if redis.call("EXISTS", key) == 1 then
        return redis.error_reply("invalid token bucket hash")
    end
    tokens = capacity
    updated_at = now
elseif not token_raw or not updated_raw then
    return redis.error_reply("incomplete token bucket state")
else
    tokens = tonumber(token_raw)
    updated_at = tonumber(updated_raw)
    if tokens == nil or updated_at == nil then
        return redis.error_reply("non-numeric token bucket state")
    end

    local elapsed = math.max(0, now - updated_at)
    tokens = math.min(capacity, tokens + elapsed * refill_rate)
end

local allowed = 0
if tokens >= cost then
    tokens = tokens - cost
    allowed = 1
end

redis.call("HSET", key, "tokens", tokens, "updated_at", now)
local ttl = math.max(1, math.ceil(capacity / refill_rate))
redis.call("EXPIRE", key, ttl)

return allowed
"""


class RedisTokenBucket:
    def __init__(
        self,
        client: Redis,
        capacity: int,
        refill_rate: float,
        key_prefix: str = "rate_limit",
    ) -> None:
        if capacity <= 0:
            raise ValueError("capacity must be positive")
        if refill_rate <= 0:
            raise ValueError("refill_rate must be positive")
        if not key_prefix:
            raise ValueError("key_prefix must not be empty")

        self.client = client
        self.capacity = float(capacity)
        self.refill_rate = refill_rate
        self.key_prefix = key_prefix

    async def allow(self, key: str, cost: float = 1.0) -> bool:
        if not key:
            raise ValueError("key must not be empty")
        if cost <= 0 or cost > self.capacity:
            raise ValueError("cost must be > 0 and <= capacity")

        result = await self.client.eval(
            _TOKEN_BUCKET_SCRIPT,
            1,
            f"{self.key_prefix}:{key}",
            self.capacity,
            self.refill_rate,
            cost,
        )
        return bool(result)