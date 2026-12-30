import json
import os
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

import jwt
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from main import (
    app as api_app,
    health_live,
    health_ready,
    lifespan,
    rate_limit_middleware,
)
from redis_token_bucket import RedisTokenBucket


class FailingRateLimiter:
    def __init__(self, fail_on_user_key: bool = False) -> None:
        self.fail_on_user_key = fail_on_user_key
        self.calls: list[str] = []

    async def allow(self, key: str) -> bool:
        self.calls.append(key)
        if not self.fail_on_user_key or key.startswith("user:"):
            raise RedisConnectionError("simulated Redis outage")
        return True


class FailingRedisClient:
    async def ping(self) -> bool:
        raise RedisConnectionError("simulated Redis outage")


class RateLimitMiddlewareTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.client = Redis(host="127.0.0.1", port=6379, decode_responses=True)
        await self.client.ping()

        self.keys: list[str] = []
        self.secret = "test-secret-for-middleware-tests-32bytes"
        self.app = FastAPI()
        self.app.state.jwt_secret = self.secret
        self.app.state.redis = self.client
        self.app.state.rate_limiter = RedisTokenBucket(
            self.client,
            capacity=3,
            refill_rate=0.000001,
        )

    async def asyncTearDown(self) -> None:
        try:
            if self.keys:
                await self.client.delete(*self.keys)
        finally:
            await self.client.aclose()

    def new_host(self) -> str:
        return f"test-{uuid4().hex}"

    def new_user_id(self) -> str:
        return f"user-{uuid4().hex}"

    def make_token(self, user_id: str) -> str:
        return jwt.encode(
            {"sub": user_id, "exp": int(time.time()) + 60},
            self.secret,
            algorithm="HS256",
        )

    async def send_request(
        self,
        client_host: str,
        authorization: str | None = None,
        user_id: str | None = None,
        path: str = "/",
        forwarded_for: str | None = None,
    ) -> JSONResponse:
        rate_limit_ip = (
            forwarded_for.split(",", maxsplit=1)[0].strip()
            if forwarded_for is not None
            else client_host
        )
        ip_key = f"rate_limit:ip:{rate_limit_ip}"
        if ip_key not in self.keys:
            self.keys.append(ip_key)

        if user_id is not None:
            user_key = f"rate_limit:user:{user_id}"
            if user_key not in self.keys:
                self.keys.append(user_key)

        headers = []
        if authorization is not None:
            headers.append((b"authorization", authorization.encode("ascii")))
        if forwarded_for is not None:
            headers.append((b"x-forwarded-for", forwarded_for.encode("ascii")))

        request = Request({
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode("ascii"),
            "query_string": b"",
            "root_path": "",
            "headers": headers,
            "client": (client_host, 12345),
            "server": ("testserver", 80),
            "app": self.app,
        })

        async def call_next(request: Request) -> JSONResponse:
            return JSONResponse({
                "user_id": getattr(request.state, "user_id", None),
            })

        return await rate_limit_middleware(request, call_next)

    async def test_missing_token_returns_401(self) -> None:
        response = await self.send_request(self.new_host())

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.headers["www-authenticate"], "Bearer")

    async def test_invalid_token_returns_401(self) -> None:
        response = await self.send_request(
            self.new_host(),
            authorization="Bearer invalid-token",
        )

        self.assertEqual(response.status_code, 401)

    async def test_valid_token_reaches_endpoint(self) -> None:
        user_id = self.new_user_id()
        response = await self.send_request(
            self.new_host(),
            authorization=f"Bearer {self.make_token(user_id)}",
            user_id=user_id,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.body), {"user_id": user_id})

    async def test_ip_limit_is_checked_before_authentication(self) -> None:
        host = self.new_host()
        statuses = []

        for _ in range(4):
            response = await self.send_request(host)
            statuses.append(response.status_code)

        self.assertEqual(statuses, [401, 401, 401, 429])

    async def test_vercel_uses_validated_forwarded_client_ip(self) -> None:
        with patch.dict(os.environ, {"VERCEL": "1"}):
            response = await self.send_request(
                "10.0.0.8",
                forwarded_for="198.51.100.23",
            )

        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            await self.client.exists("rate_limit:ip:198.51.100.23"),
            1,
        )
        self.assertEqual(
            await self.client.exists("rate_limit:ip:10.0.0.8"),
            0,
        )

    async def test_vercel_rejects_missing_or_invalid_forwarded_ip(self) -> None:
        with patch.dict(os.environ, {"VERCEL": "1"}):
            missing = await self.send_request("10.0.0.8")
            invalid = await self.send_request(
                "10.0.0.9",
                forwarded_for="not-an-ip",
            )

        self.assertEqual(missing.status_code, 400)
        self.assertEqual(invalid.status_code, 400)

    async def test_user_limit_applies_across_different_ips(self) -> None:
        user_id = self.new_user_id()
        token = self.make_token(user_id)
        statuses = []

        for _ in range(4):
            response = await self.send_request(
                self.new_host(),
                authorization=f"Bearer {token}",
                user_id=user_id,
            )
            statuses.append(response.status_code)

        self.assertEqual(statuses, [200, 200, 200, 429])

    async def test_redis_failure_during_ip_check_returns_503(self) -> None:
        self.app.state.rate_limiter = FailingRateLimiter()

        with self.assertLogs("main", level="ERROR"):
            response = await self.send_request(self.new_host())

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            json.loads(response.body),
            {"detail": "Rate limiter unavailable"},
        )

    async def test_redis_failure_during_user_check_returns_503(self) -> None:
        limiter = FailingRateLimiter(fail_on_user_key=True)
        self.app.state.rate_limiter = limiter
        user_id = self.new_user_id()

        with self.assertLogs("main", level="ERROR"):
            response = await self.send_request(
                self.new_host(),
                authorization=f"Bearer {self.make_token(user_id)}",
                user_id=user_id,
            )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(len(limiter.calls), 2)
        self.assertTrue(limiter.calls[0].startswith("ip:"))
        self.assertEqual(limiter.calls[1], f"user:{user_id}")

    async def test_live_health_check_bypasses_auth_and_rate_limiter(self) -> None:
        limiter = FailingRateLimiter()
        self.app.state.rate_limiter = limiter

        response = await self.send_request(self.new_host(), path="/health/live")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(limiter.calls, [])
        self.assertEqual(health_live(), {"status": "ok"})

    async def test_swagger_paths_bypass_auth_and_rate_limiter(self) -> None:
        limiter = FailingRateLimiter()
        self.app.state.rate_limiter = limiter

        response = await self.send_request(self.new_host(), path="/docs")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(limiter.calls, [])

    def test_swagger_documents_bearer_auth_and_rate_limit_responses(self) -> None:
        schema = api_app.openapi()
        root_operation = schema["paths"]["/"]["get"]

        self.assertEqual(api_app.docs_url, "/docs")
        self.assertEqual(api_app.openapi_url, "/openapi.json")
        self.assertEqual(root_operation["security"], [{"HTTPBearer": []}])
        self.assertIn("429", root_operation["responses"])
        self.assertIn("503", root_operation["responses"])
        self.assertIn("/health/ready", schema["paths"])

    async def test_readiness_returns_503_when_redis_is_unavailable(self) -> None:
        self.app.state.redis = FailingRedisClient()
        request = Request({"type": "http", "app": self.app})

        with self.assertLogs("main", level="ERROR"):
            response = await health_ready(request)

        self.assertIsInstance(response, JSONResponse)
        self.assertEqual(response.status_code, 503)

    async def test_production_rejects_non_tls_redis_url(self) -> None:
        environment = {
            "APP_ENV": "production",
            "JWT_SECRET": self.secret,
            "REDIS_URL": "redis://localhost:6379/0",
        }

        with patch.dict(os.environ, environment):
            with self.assertRaisesRegex(RuntimeError, "TLS REDIS_URL"):
                async with lifespan(FastAPI()):
                    self.fail("Production must reject a non-TLS Redis URL")
