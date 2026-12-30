from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import ipaddress
import logging
import os
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPBearer
from jwt import InvalidTokenError
import redis.asyncio as redis
from redis.backoff import NoBackoff
from redis.asyncio.retry import Retry
from redis.exceptions import RedisError
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response

from jwt_auth import get_user_id
from redis_token_bucket import RedisTokenBucket


logger = logging.getLogger(__name__)
_HEALTH_PATHS = {"/health/live", "/health/ready"}
_docs_setting = os.environ.get("ENABLE_API_DOCS")
_DOCS_ENABLED = (
    _docs_setting.lower() in {"1", "true", "yes"}
    if _docs_setting is not None
    else os.environ.get("APP_ENV", "development").lower() != "production"
)
_DOCS_PATHS = (
    {"/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"}
    if _DOCS_ENABLED
    else set()
)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    jwt_secret = os.environ.get("JWT_SECRET")
    if jwt_secret is None or len(jwt_secret.encode("utf-8")) < 32:
        raise RuntimeError("JWT_SECRET must be set and at least 32 bytes")

    redis_url = os.environ.get("REDIS_URL")
    production = os.environ.get("APP_ENV", "development").lower() == "production"
    if production and (
        redis_url is None or urlsplit(redis_url).scheme != "rediss"
    ):
        raise RuntimeError("Production requires a TLS REDIS_URL using rediss://")

    connection_options = {
        "decode_responses": True,
        "socket_connect_timeout": 2.0,
        "socket_timeout": 2.0,
        "health_check_interval": 30,
        "retry": Retry(NoBackoff(), 1),
    }
    if redis_url is not None:
        if urlsplit(redis_url).scheme == "rediss":
            connection_options["ssl_cert_reqs"] = "required"
        client = redis.Redis.from_url(redis_url, **connection_options)
    else:
        redis_host = os.environ.get("REDIS_HOST", "127.0.0.1")
        client = redis.Redis(
            host=redis_host,
            port=6379,
            **connection_options,
        )

    try:
        await client.ping()
        app.state.redis = client
        app.state.rate_limiter = RedisTokenBucket(
            client,
            capacity=3,
            refill_rate=0.01,
            key_prefix=os.environ.get("REDIS_KEY_PREFIX", "rate_limit"),
        )
        app.state.jwt_secret = jwt_secret
        yield
    finally:
        await client.aclose()


app = FastAPI(
    lifespan=lifespan,
    docs_url="/docs" if _DOCS_ENABLED else None,
    redoc_url="/redoc" if _DOCS_ENABLED else None,
    openapi_url="/openapi.json" if _DOCS_ENABLED else None,
)


def get_client_ip(request: Request) -> str | None:
    if os.environ.get("VERCEL") == "1":
        forwarded_for = request.headers.get("x-forwarded-for")
        if forwarded_for is None:
            return None

        address = forwarded_for.split(",", maxsplit=1)[0].strip()
        try:
            return str(ipaddress.ip_address(address))
        except ValueError:
            return None

    client = request.client
    return client.host if client is not None else None


@app.middleware("http")
async def rate_limit_middleware(
    request: Request,
    call_next: RequestResponseEndpoint,
) -> Response:
    if request.url.path in _HEALTH_PATHS or request.url.path in _DOCS_PATHS:
        return await call_next(request)

    client_ip = get_client_ip(request)
    if client_ip is None:
        return JSONResponse(
            status_code=400,
            content={"detail": "Client address unavailable"},
        )

    limiter = request.app.state.rate_limiter

    try:
        ip_allowed = await limiter.allow(f"ip:{client_ip}")
    except RedisError:
        logger.exception("Redis failed during IP rate-limit check")
        return JSONResponse(
            status_code=503,
            content={"detail": "Rate limiter unavailable"},
        )

    if not ip_allowed:
        return JSONResponse(
            status_code=429,
            content={"detail": "Too many requests"},
        )

    authorization = request.headers.get("authorization")
    if authorization is None:
        return JSONResponse(
            status_code=401,
            content={"detail": "Bearer token required"},
            headers={"WWW-Authenticate": "Bearer"},
        )

    scheme, separator, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not separator or not token:
        return JSONResponse(
            status_code=401,
            content={"detail": "Bearer token required"},
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        user_id = get_user_id(token, request.app.state.jwt_secret)
    except InvalidTokenError:
        return JSONResponse(
            status_code=401,
            content={"detail": "Invalid or expired token"},
            headers={"WWW-Authenticate": "Bearer"},
        )

    request.state.user_id = user_id

    try:
        user_allowed = await limiter.allow(f"user:{user_id}")
    except RedisError:
        logger.exception("Redis failed during user rate-limit check")
        return JSONResponse(
            status_code=503,
            content={"detail": "Rate limiter unavailable"},
        )

    if not user_allowed:
        return JSONResponse(
            status_code=429,
            content={"detail": "Too many requests"},
        )

    return await call_next(request)


@app.get(
    "/health/live",
    tags=["Health"],
    summary="Check whether the application process is running",
)
def health_live() -> dict[str, str]:
    return {"status": "ok"}


@app.get(
    "/health/ready",
    tags=["Health"],
    summary="Check whether Redis is reachable",
    response_model=None,
    responses={503: {"description": "Redis is unavailable"}},
)
async def health_ready(request: Request) -> dict[str, str] | JSONResponse:
    try:
        await request.app.state.redis.ping()
    except RedisError:
        logger.exception("Redis failed during readiness check")
        return JSONResponse(
            status_code=503,
            content={"status": "not_ready"},
        )
    return {"status": "ready"}


_bearer_auth = HTTPBearer()


@app.get(
    "/",
    tags=["Rate limiter"],
    summary="Call the rate-limited API endpoint",
    description=(
        "Each successful call consumes a token from both the client IP and "
        "authenticated user's buckets."
    ),
    dependencies=[Depends(_bearer_auth)],
    responses={
        401: {"description": "Bearer token is missing or invalid"},
        429: {"description": "The IP or user rate limit has been exceeded"},
        503: {"description": "The Redis rate limiter is unavailable"},
    },
)
def read_root(request: Request) -> dict[str, str]:
    return {
        "message": "Rate limiter API is running",
        "user_id": request.state.user_id,
    }