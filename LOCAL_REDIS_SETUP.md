# Local Redis Setup (Windows)

Guide to run Redis and its Web UI locally for `HRM-backend` development.

---

## 1. Start Local Redis in Docker
Run this once in PowerShell:

```powershell
docker run -d `
  --name deskfloow-redis `
  -p 127.0.0.1:6379:6379 `
  --restart unless-stopped `
  redis:7-alpine `
  --maxmemory 128mb `
  --maxmemory-policy allkeys-lru
```

Verify Redis is responding:
```powershell
docker exec -it deskfloow-redis redis-cli ping
# Expected output: PONG
```

---

## 2. Configure `HRM-backend`
1. Install Python dependencies (includes `redis>=5.0.0`):
   ```powershell
   cd d:\HRM\HRM-backend
   .\.venv\Scripts\activate
   pip install -r requirements.txt
   ```
2. Add `REDIS_URL` to `d:\HRM\HRM-backend\.env`:
   ```env
   REDIS_URL=redis://127.0.0.1:6379/0
   ```
3. Start the backend as usual:
   ```powershell
   uvicorn app.main:app --reload --port 8000
   ```

> **Fail-Open Behavior:** If `REDIS_URL` is omitted or `deskfloow-redis` is stopped, `HRM-backend` automatically falls back to PostgreSQL without errors.

---

## 3. Start Local Redis Web UI (Optional)
Run `redis-commander` on port **`8082`** (kept separate from `8081` so it does not conflict with the EC2 SSH tunnel):

```powershell
docker run -d `
  --name deskfloow-redis-ui `
  -p 127.0.0.1:8082:8081 `
  --restart unless-stopped `
  -e REDIS_HOSTS="local:host.docker.internal:6379:0" `
  rediscommander/redis-commander:latest
```

Open **`http://localhost:8082`** in your browser to inspect cached keys:
- `user:active:<id>` (`"1"`, TTL `300s`)
- `outlet:<id>:booking_policy` (JSON, TTL `3600s`)
- `outlet:<id>:analytics:<date>:<days>` (JSON, TTL `90s`)
- `rl:<scope>:<ip>` (Rate-limit counter, TTL `60s`)

---

## 4. Useful Local Commands
```powershell
# Stop / Start Redis
docker stop deskfloow-redis
docker start deskfloow-redis

# Stop / Start Web UI
docker stop deskfloow-redis-ui
docker start deskfloow-redis-ui

# Inspect keys via CLI
docker exec -it deskfloow-redis redis-cli --scan --pattern "*"

# Clear all local cached keys (safe — only affects local dev DB 0)
docker exec -it deskfloow-redis redis-cli FLUSHDB
```
