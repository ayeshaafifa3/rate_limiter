# Distributed API Rate Limiter

A learning project that implements a distributed Token Bucket rate limiter with
Python, FastAPI, Redis, and a Redis Lua script. It demonstrates how IP and
authenticated-user limits can be shared by multiple application processes.

## Features

- Token Bucket algorithm with configurable capacity and refill rate.
- Redis-backed state shared between application instances.
- Atomic Redis Lua script using Redis server time.
- IP limits and user limits based on a verified JWT `sub` claim.
- FastAPI middleware returns HTTP 429 when a bucket is exhausted.
- Docker Compose deployment with Redis and Nginx.
- Unit, Redis integration, middleware, and concurrency tests.
- A command-line Redis benchmark reporting throughput and latency percentiles.
- Health endpoints, Redis connection timeouts, and fail-closed HTTP 503 handling.
- A production Compose template for two app instances and TLS-managed Redis.
- Vercel FastAPI runtime configuration (API only; Redis remains external).

## Request flow

```text
Client -> Nginx -> FastAPI middleware -> Redis Lua script
                         |                    |
                         |-- IP bucket -------|
                         |-- verify JWT
                         |-- user bucket -----|
                         -> endpoint or HTTP 401/429
```

For each request, the middleware checks the client IP first. It then validates
the bearer token and, if valid, checks the user bucket. The user ID is taken
from the signed JWT's `sub` claim, not from a client-supplied identity header.
Missing or invalid tokens return 401; exhausted buckets return 429.

Each bucket is stored in Redis under a key such as
`rate_limit:ip:<address>` or `rate_limit:user:<id>`. Its hash contains the
remaining `tokens` and the `updated_at` time. One Lua execution reads the
bucket, refills it, decides whether to allow the request, writes the state,
and sets a TTL. Redis runs each script atomically, preventing simultaneous
requests from spending the same token.

The IP and user checks are separate atomic operations, not one combined
transaction. A request can consume an IP token and then be rejected by its
user bucket.

## Requirements

- Python and the packages in `requirements.txt` for local development/tests.
- A running Redis server for tests, local execution, and benchmarking.
- Docker Desktop with Docker Compose for the container deployment.

The development commands below use Ubuntu under WSL, where this project has
been tested with Python 3.14 and Redis. From PowerShell, start Redis if needed:

```powershell
wsl.exe -d Ubuntu -- sudo service redis-server start
wsl.exe -d Ubuntu -- redis-cli ping
```

The expected Redis response is `PONG`.

## Run locally in WSL

From the project directory in Ubuntu:

```bash
cd /mnt/c/Users/acer/Desktop/rate_limiter
~/rate-limiter-venv/bin/python -m pip install -r requirements.txt
export REDIS_HOST=127.0.0.1
export JWT_SECRET="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
printf 'JWT_SECRET=%s\n' "$JWT_SECRET" > .env
~/rate-limiter-venv/bin/uvicorn main:app --host 0.0.0.0 --port 8000
```

The `.env` file is ignored by Git. The app refuses to start unless the secret
is at least 32 bytes.

In another WSL shell, generate a short-lived test token and call the endpoint:

```bash
cd /mnt/c/Users/acer/Desktop/rate_limiter
set -a
. ./.env
set +a
TOKEN=$(~/rate-limiter-venv/bin/python -c 'import jwt, os, time; print(jwt.encode({"sub":"alice","exp":int(time.time())+300}, os.environ["JWT_SECRET"], algorithm="HS256"))')
curl -i -H "Authorization: Bearer $TOKEN" http://localhost:8000/
```

The root endpoint returns JSON containing the API message and verified
`user_id`. Requests without a bearer token return 401. With a fresh bucket,
three requests can pass before the next request is rate-limited; the exact
result also depends on prior traffic and elapsed refill time.

## Explore the API in Swagger UI

In the development Compose stack, open `http://localhost:18081/docs`. Swagger
UI lists the root API and health endpoints. Click **Authorize**, paste a
short-lived bearer token (the token only, without the word `Bearer`), then
select **GET /**, click **Try it out**, and click **Execute**. The response
panel shows the HTTP status and JSON body. Repeat the request quickly to see
the rate limiter return 429 after the bucket is empty.

Generate a five-minute demo token in PowerShell:

```powershell
$token = docker compose -p rate-limiter-demo exec -T app python -c "import jwt, os, time; print(jwt.encode({'sub':'manual-user','exp':int(time.time())+300}, os.environ['JWT_SECRET'], algorithm='HS256'))"
```

Swagger UI is enabled in development only. Production sets `APP_ENV=production`
and disables Swagger, ReDoc, and the OpenAPI document.

## Run with Docker Compose

From PowerShell in the project directory, generate a local secret and write it
to the ignored `.env` file:

```powershell
$secret = python -c "import secrets; print(secrets.token_hex(32))"
"JWT_SECRET=$secret" | Set-Content -Encoding ascii .env
$env:NGINX_PORT = "8081"
docker compose up --build
```

`8081` is used here because `8080` was occupied in the development
environment. If another port is available, change `NGINX_PORT`. The
development proxy binds to `127.0.0.1` by default; only set
`NGINX_BIND_ADDRESS` if you intentionally want to expose it beyond this
machine. Do not commit `.env`; `.gitignore` excludes it. `.env.example` is a
blank template.

In another PowerShell window, an unauthenticated request should return 401:

```powershell
curl.exe -i http://localhost:8081/
```

Generate a short-lived test token inside the app container and make an
authenticated request:

```powershell
$token = docker compose exec app python -c "import jwt, os, time; print(jwt.encode({'sub':'alice','exp':int(time.time())+300}, os.environ['JWT_SECRET'], algorithm='HS256'))"
curl.exe -i -H "Authorization: Bearer $token" http://localhost:8081/
```

Stop the stack with `docker compose down`. The named Redis data volume remains
so Redis data can survive container recreation.

Nginx overwrites `X-Forwarded-For` with the connecting peer address, and the
app container is not published directly to the host. Uvicorn is configured to
trust forwarded headers; preserve this network boundary or restrict trusted
proxy addresses in another deployment.

## Production deployment template (Ubuntu VM)

The production files are a deployment template, not a deployed service. They
expect two app containers on one Ubuntu 24.04 VM, a managed Redis endpoint
using TLS, and host-installed Nginx with Certbot. The app containers publish
their ports only on `127.0.0.1`; Nginx load-balances between them. The managed
Redis service must allow network access from the VM and provide a valid TLS
certificate.

**Availability boundary:** this setup has two app processes but one VM. A VM,
host Nginx, or host-network failure still takes the API offline. Managed Redis
high availability does not make the application host highly available.

1. Provision an Ubuntu 24.04 VM, configure restricted SSH access, and allow
   inbound TCP ports 80 and 443. Point the domain's DNS record at the VM.
   Install Docker Engine and the Compose plugin using Docker's official
   instructions, then install Nginx and Certbot:

   ```bash
   sudo apt update
   sudo apt install -y nginx certbot python3-certbot-nginx
   ```

2. On the VM, clone this project and create the private production environment
   file. The generated JWT secret is written to the file, not printed:

   ```bash
   cd rate_limiter
   cp .env.production.example .env.production
   chmod 600 .env.production
   JWT_SECRET="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
   sed -i "s|^JWT_SECRET=.*|JWT_SECRET=$JWT_SECRET|" .env.production
   unset JWT_SECRET
   nano .env.production
   ```

   Replace the example `REDIS_URL` with the provider's TLS URL in the form
   `rediss://username:password@host:port/0`. URL-encode reserved password
   characters. Do not paste credentials into source control, tickets, or chat;
   `.env.production` is ignored by Git.

3. Build and start both app containers:

   ```bash
   docker compose --env-file .env.production \
     -f compose.production.yaml up -d --build
   docker compose --env-file .env.production \
     -f compose.production.yaml ps
   ```

   Production startup rejects a missing/non-TLS Redis URL and fails if Redis
   cannot be reached. The containers run as a non-root user, with a read-only
   root filesystem, dropped Linux capabilities, restart policies, and
   readiness health checks.
   Redis calls use a two-second socket timeout and one immediate retry; the
   host Nginx proxy timeout is configured to allow the bounded retry window.

4. Install the host Nginx site. Substitute your real public hostname for
   `api.example.com`; the template deliberately contains no assumed domain:

   ```bash
   DOMAIN=api.example.com
   sudo sed "s/REPLACE_WITH_YOUR_DOMAIN/$DOMAIN/" \
     deploy/nginx/rate-limiter.conf |
     sudo tee /etc/nginx/sites-available/rate-limiter >/dev/null
   sudo ln -s /etc/nginx/sites-available/rate-limiter \
     /etc/nginx/sites-enabled/rate-limiter
   sudo nginx -t
   sudo systemctl reload nginx
   sudo certbot --nginx --redirect -d "$DOMAIN"
   sudo certbot renew --dry-run
   ```

   Certbot obtains and renews the HTTPS certificate. Nginx overwrites
   `X-Forwarded-For` with the actual peer address instead of trusting a
   client-supplied forwarding header. If a trusted load balancer or CDN is
   placed in front of this VM, configure Nginx's real-IP module with only that
   proxy's published CIDRs; do not trust arbitrary forwarded headers.

5. Verify Redis readiness from the VM and HTTPS through Nginx:

   ```bash
   curl -fsS http://127.0.0.1:8001/health/ready
   curl -fsS "https://$DOMAIN/health/live"
   ```

   `/health/live` reports that the process is running. `/health/ready` pings
   Redis and returns 503 if it is unavailable. Health checks bypass bearer
   authentication and rate limiting; readiness still checks Redis.

The production outage policy is **fail closed**: Redis connection/command
errors on a rate-limit check are logged and return HTTP 503 rather than
silently allowing the request. The process also fails startup if its initial
Redis ping fails. A single-VM deployment and a managed Redis provider/domain
are not configured in this workspace, so the template has not been deployed
to an internet-facing host.

The Python base image is pinned by digest for repeatable builds. Review and
update that digest regularly to receive upstream security fixes, then rebuild
and retest the image.

## Deploy the API to Vercel

Vercel runs this FastAPI application as a Python serverless function. It does
**not** run `compose.yaml`, `compose.production.yaml`, the local Redis
container, or Nginx. Keep those files for Docker/VM deployment. The Vercel
runtime uses `main.py:app`, `requirements.txt`, `.python-version`, and
`vercel.json`.

1. Create a managed Redis database that provides a TLS `rediss://` connection
   string and supports the Redis `EVAL` command used by the token-bucket Lua
   script. Keep the endpoint private and restrict database access to the
   deployment platform when the provider allows it. Do not use the
   Docker Compose Redis container as a Vercel database; it is local to Docker.

   You may reuse an existing Redis database if it is yours and has spare
   request/storage quota. Set `REDIS_KEY_PREFIX` to a unique value for this
   project (for example, `rate_limiter_vercel_demo`) so its bucket keys do not
   collide with the other application. The database's capacity and request
   quota are still shared.

2. Create/import the public GitHub repository, then in Vercel choose **Add
   New → Project**, import `ayeshaafifa3/rate_limiter`, keep the repository
   root as the Root Directory, and deploy it with the FastAPI framework
   preset.

3. In Vercel **Project → Settings → Environment Variables**, add these values
   for Production (and Preview if you want preview deployments):

   | Name | Value |
   | --- | --- |
   | `APP_ENV` | `production` |
   | `JWT_SECRET` | A generated random secret of at least 32 bytes |
   | `REDIS_URL` | The provider's `rediss://` connection URL |
   | `REDIS_KEY_PREFIX` | A unique namespace such as `rate_limiter_vercel_demo` |
   | `ENABLE_API_DOCS` | `true` to expose the interactive Swagger UI |

   Mark secrets as sensitive when the dashboard offers that option. Never put
   their values in GitHub, `vercel.json`, or a message. Setting
   `ENABLE_API_DOCS=true` makes Swagger/OpenAPI publicly reachable; the API
   operation still requires a valid bearer JWT. Leave it unset to keep
   production documentation disabled.

4. Redeploy after adding the environment variables. Check
   `https://<your-vercel-domain>/health/live` and
   `https://<your-vercel-domain>/health/ready`. The latter checks that the
   managed Redis service is reachable.

5. To call the protected API, issue a valid HS256 JWT signed with the exact
   `JWT_SECRET` configured for the deployment. This project verifies tokens
   but intentionally does not include a public token-issuing endpoint. Do not
   expose the signing secret in a browser app. If Swagger is enabled, use
   **Authorize** and enter a short-lived token; then execute `GET /`.

When running on Vercel, the middleware reads and validates Vercel's
`X-Forwarded-For` client IP header (Vercel documents that it overwrites this
header to prevent spoofing). Outside Vercel, it uses the ASGI client address.

The Vercel configuration can be validated locally with the Vercel CLI, but an
actual deployment requires a signed-in Vercel account and managed Redis
credentials. The deployment platform's Redis TCP/TLS connection support,
timeouts, and Lua `EVAL` compatibility must be verified against the chosen
provider before treating the public deployment as operational.

## Run the tests

With Redis running, execute the suite from PowerShell:

```powershell
wsl.exe -d Ubuntu -- sh -lc "cd /mnt/c/Users/acer/Desktop/rate_limiter && ~/rate-limiter-venv/bin/python -m unittest discover -s tests -v"
```

The suite covers:

- Pure-Python bucket capacity, refill, and invalid request costs.
- Redis-backed capacity, refill, TTL, independent keys, and concurrent calls.
- Middleware authentication responses, IP limits, and per-user limits across
  different IP addresses.
- Redis-outage 503 behavior, health endpoints, and production TLS-URL checks.

The middleware tests invoke the middleware directly with a synthetic ASGI
request and real Redis. They do not test a network socket or Nginx. A Docker
request flow was also smoke-tested separately during development.

## Benchmark and scalability

The benchmark calls the Redis-backed limiter directly. It does not include
FastAPI, Nginx, TLS, or a network between application and Redis. Run it in WSL
with Redis available:

```bash
cd /mnt/c/Users/acer/Desktop/rate_limiter
~/rate-limiter-venv/bin/python benchmark.py --help
~/rate-limiter-venv/bin/python benchmark.py \
  --requests 10000 --concurrency 50 --clients 1000 \
  --capacity 100 --refill-rate 1
```

`--clients` controls the number of independent bucket keys. To stress one hot
key instead, run with `--clients 1`. To compare concurrency, keep requests,
bucket count, capacity, and refill rate fixed while changing
`--concurrency`. The script reports allowed/rejected checks, total throughput,
and p50/p95/p99 per-check latency. It deletes its temporary keys after a
successful run; if interrupted, the bucket TTL eventually removes them.

One local sample was run in WSL2 (Ubuntu, Python 3.14.4, Redis 8.0.5, 12
reported CPUs, Intel Core i5-1335U). Each row used 10,000 checks, 1,000
distinct buckets, capacity 100, and refill rate 1 token/second:

| Concurrent workers | Checks/second | p50 (ms) | p95 (ms) | p99 (ms) |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 4,091.9 | 0.140 | 0.528 | 0.740 |
| 10 | 11,609.8 | 0.822 | 1.277 | 2.097 |
| 50 | 11,212.1 | 4.119 | 5.774 | 9.561 |
| 100 | 10,556.7 | 8.547 | 11.429 | 20.971 |

Throughput improved substantially from one to ten workers, then plateaued;
raising concurrency to 100 increased tail latency and slightly reduced
throughput. In a separate one-key run with 1,000 checks, 50 workers, capacity 10, and
refill rate 1 token/second, exactly 10 checks were allowed and 990 rejected.
That run reached 9,287.8 checks/second, with p95 latency 8.926 ms.

These are single local samples, not production capacity guarantees. Redis
executes scripts atomically, and each script performs constant work relative
to the number of buckets. Overall memory grows with the number of active
bucket keys until their TTLs expire. Each authenticated API request makes two
Redis checks (IP and user), so the direct benchmark's checks/second is not the
same as end-to-end HTTP requests/second. Repeat runs and measure the actual
network, Redis topology, application, and proxy before making capacity
decisions.

Each benchmark check is O(1) work in the Lua script. The benchmark keeps one
latency value per request (O(requests) space) and sorts those values after the
timed run (O(requests log requests) time); it also creates O(concurrency)
worker tasks.

## Configuration and limitations

- The production middleware's capacity (`3`) and refill rate (`0.01` tokens
  per second) are set in `main.py`; the `RedisTokenBucket` class accepts
  different values.
- JWT verification accepts HS256 and requires `sub` and `exp`. The project
  validates tokens but does not provide a login or token-issuing endpoint.
- The development Compose stack uses one local Redis instance. Production
  requires a managed TLS Redis URL; provider failover behavior must be checked
  with that provider.
- Production Compose starts two app containers on one VM. The VM remains a
  single point of failure; use multiple hosts and a load balancer for host
  availability.
- This is an educational implementation, not a complete production service:
  it does not add `Retry-After` headers, dynamic per-route policies, automated
  monitoring/alerting, or infrastructure provisioning.

## Interview practice

Try answering these aloud, then compare your answer with the key idea:

1. **Why use a Token Bucket instead of a fixed window?** A bucket allows a
   bounded burst while replenishing at a steady rate; a fixed window can allow
   a large burst across a window boundary.
2. **Why put the decision in a Redis Lua script?** The read-refill-decide-write
   sequence must be atomic; otherwise concurrent requests can spend the same
   token.
3. **Why use Redis server time?** All app instances make refill decisions
   against one clock, avoiding inconsistent app-host clocks.
4. **How is a user limit shared across IP addresses and app instances?** The
   verified JWT subject forms a shared Redis key, and all instances use the
   same Redis.
5. **What happens if Redis is unavailable, and what would you decide for a
   production service?** This app does not fail open; discuss explicit
   fail-open versus fail-closed behavior, dependency health, retries, and
   user impact before changing that policy.

**Practice exercise:** Run the benchmark at concurrency 10, 50, and 100 for
both one client and 1,000 clients. Explain how the hot key affects latency and
why increasing concurrency eventually stops improving throughput.
