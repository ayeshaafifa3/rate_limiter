from token_bucket import TokenBucket


class InMemoryRateLimiter:
    def __init__(self, capacity: int, refill_rate: float) -> None:
        self.capacity = capacity
        self.refill_rate = refill_rate
        self.buckets: dict[str, TokenBucket] = {}

    def allow(self, key: str, cost: float = 1.0) -> bool:
        if not key:
            raise ValueError("key must not be empty")

        bucket = self.buckets.get(key)
        if bucket is None:
            bucket = TokenBucket(self.capacity, self.refill_rate)
            self.buckets[key] = bucket

        return bucket.allow(cost)