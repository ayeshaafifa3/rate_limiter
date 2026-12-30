import asyncio
import unittest
from uuid import uuid4

from redis.asyncio import Redis
from redis_token_bucket import RedisTokenBucket


class RedisTokenBucketTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.client = Redis(
            host="127.0.0.1",
            port=6379,
            decode_responses=True,
        )
        await self.client.ping()
        self.keys: list[str] = []

    async def asyncTearDown(self) -> None:
        try:
            if self.keys:
                await self.client.delete(*self.keys)
        finally:
            await self.client.aclose()

    def new_key(self) -> str:
        key = f"test:{uuid4().hex}"
        self.keys.append(f"rate_limit:{key}")
        return key

    async def test_capacity_is_enforced(self) -> None:
        limiter = RedisTokenBucket(self.client, capacity=3, refill_rate=0.000001)
        key = self.new_key()

        results = [await limiter.allow(key) for _ in range(4)]

        self.assertEqual(results, [True, True, True, False])

    async def test_keys_have_independent_buckets(self) -> None:
        limiter = RedisTokenBucket(self.client, capacity=3, refill_rate=0.000001)
        alice = self.new_key()
        bob = self.new_key()

        for _ in range(3):
            self.assertTrue(await limiter.allow(alice))

        self.assertFalse(await limiter.allow(alice))
        self.assertTrue(await limiter.allow(bob))

    async def test_custom_prefix_isolates_bucket_state(self) -> None:
        key = f"test:{uuid4().hex}"
        prefix = f"rate_limiter_demo:{uuid4().hex}"
        self.keys.append(f"{prefix}:{key}")
        self.keys.append(f"rate_limit:{key}")
        first_limiter = RedisTokenBucket(
            self.client,
            capacity=1,
            refill_rate=0.000001,
            key_prefix=prefix,
        )
        second_limiter = RedisTokenBucket(
            self.client,
            capacity=1,
            refill_rate=0.000001,
        )

        self.assertTrue(await first_limiter.allow(key))
        self.assertFalse(await first_limiter.allow(key))
        self.assertTrue(await second_limiter.allow(key))

    async def test_concurrent_requests_respect_capacity(self) -> None:
        limiter = RedisTokenBucket(self.client, capacity=3, refill_rate=0.000001)
        key = self.new_key()

        results = await asyncio.gather(*(limiter.allow(key) for _ in range(4)))

        self.assertEqual(sum(results), 3)

    async def test_bucket_refills_and_has_ttl(self) -> None:
        limiter = RedisTokenBucket(self.client, capacity=10, refill_rate=1.0)
        key = self.new_key()

        self.assertTrue(await limiter.allow(key, cost=10))
        self.assertFalse(await limiter.allow(key, cost=1))
        self.assertGreater(await self.client.ttl(self.keys[-1]), 0)

        await asyncio.sleep(1.1)

        self.assertTrue(await limiter.allow(key, cost=1))