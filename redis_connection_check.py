import asyncio
import redis.asyncio as redis


async def main() -> None:
    client = redis.Redis(
        host="127.0.0.1",
        port=6379,
        decode_responses=True,
    )
    try:
        print("PING:", await client.ping())
    finally:
        await client.aclose()


asyncio.run(main())