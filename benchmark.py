import argparse
import asyncio
import math
import os
from time import perf_counter
from uuid import uuid4

from redis.asyncio import Redis

from redis_token_bucket import RedisTokenBucket


def positive_int(value: str) -> int:
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def positive_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("must be a positive finite number")
    return number


def percentile(sorted_values: list[float], fraction: float) -> float:
    rank = max(1, math.ceil(fraction * len(sorted_values)))
    return sorted_values[rank - 1]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Benchmark Redis-backed token bucket request latency."
    )
    parser.add_argument(
        "--requests",
        type=positive_int,
        default=10000,
        help="total rate-limit checks to perform",
    )
    parser.add_argument(
        "--concurrency",
        type=positive_int,
        default=50,
        help="number of concurrent async workers",
    )
    parser.add_argument(
        "--clients",
        type=positive_int,
        default=100,
        help="number of independent bucket keys",
    )
    parser.add_argument(
        "--capacity",
        type=positive_int,
        default=100,
        help="token capacity for each bucket",
    )
    parser.add_argument(
        "--refill-rate",
        type=positive_float,
        default=10.0,
        help="tokens added per second to each bucket",
    )
    parser.add_argument(
        "--redis-host",
        default=os.environ.get("REDIS_HOST", "127.0.0.1"),
        help="Redis hostname (default: REDIS_HOST or 127.0.0.1)",
    )
    parser.add_argument("--redis-port", type=positive_int, default=6379)

    args = parser.parse_args()
    if args.concurrency > args.requests:
        parser.error("--concurrency cannot exceed --requests")
    if args.redis_port > 65535:
        parser.error("--redis-port must be between 1 and 65535")
    return args


async def run_benchmark(args: argparse.Namespace) -> None:
    client = Redis(
        host=args.redis_host,
        port=args.redis_port,
        decode_responses=True,
    )
    limiter = RedisTokenBucket(
        client,
        capacity=args.capacity,
        refill_rate=args.refill_rate,
    )
    run_id = uuid4().hex
    key_count = min(args.clients, args.requests)
    redis_keys = [
        f"rate_limit:benchmark:{run_id}:{index}"
        for index in range(key_count)
    ]
    latencies_ms = [0.0] * args.requests
    connected = False

    try:
        await client.ping()
        connected = True

        async def worker(worker_id: int) -> int:
            allowed_count = 0
            for request_index in range(
                worker_id,
                args.requests,
                args.concurrency,
            ):
                client_index = request_index % args.clients
                key = f"benchmark:{run_id}:{client_index}"
                started_at = perf_counter()
                allowed = await limiter.allow(key)
                latencies_ms[request_index] = (
                    perf_counter() - started_at
                ) * 1000
                allowed_count += int(allowed)
            return allowed_count

        started_at = perf_counter()
        worker_results = await asyncio.gather(
            *(worker(worker_id) for worker_id in range(args.concurrency))
        )
        elapsed_seconds = perf_counter() - started_at
    finally:
        try:
            if connected:
                await client.delete(*redis_keys)
        finally:
            await client.aclose()

    sorted_latencies = sorted(latencies_ms)
    allowed_count = sum(worker_results)
    print(f"Redis: {args.redis_host}:{args.redis_port}")
    print(f"Requests: {args.requests}")
    print(f"Concurrent workers: {args.concurrency}")
    print(f"Distinct buckets: {key_count}")
    print(f"Allowed: {allowed_count}")
    print(f"Rejected: {args.requests - allowed_count}")
    print(f"Elapsed: {elapsed_seconds:.3f} seconds")
    print(f"Throughput: {args.requests / elapsed_seconds:.1f} checks/second")
    print(f"Latency p50: {percentile(sorted_latencies, 0.50):.3f} ms")
    print(f"Latency p95: {percentile(sorted_latencies, 0.95):.3f} ms")
    print(f"Latency p99: {percentile(sorted_latencies, 0.99):.3f} ms")


if __name__ == "__main__":
    asyncio.run(run_benchmark(parse_args()))
