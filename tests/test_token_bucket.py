import time
import unittest

from token_bucket import TokenBucket


class TokenBucketTests(unittest.TestCase):
    def test_starts_full_and_rejects_when_empty(self) -> None:
        bucket = TokenBucket(capacity=2, refill_rate=0.000001)

        self.assertTrue(bucket.allow())
        self.assertTrue(bucket.allow())
        self.assertFalse(bucket.allow())

    def test_refills_after_time_passes(self) -> None:
        bucket = TokenBucket(capacity=1, refill_rate=1.0)

        self.assertTrue(bucket.allow())
        self.assertFalse(bucket.allow())

        time.sleep(1.1)

        self.assertTrue(bucket.allow())

    def test_rejects_invalid_request_costs(self) -> None:
        bucket = TokenBucket(capacity=2, refill_rate=0.000001)

        with self.assertRaises(ValueError):
            bucket.allow(cost=0)

        with self.assertRaises(ValueError):
            bucket.allow(cost=3)