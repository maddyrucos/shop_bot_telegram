# VPS deployment: private demo pilot

**Not a production payment service.** The catalog and prices are synthetic.
Never enable real money transfer, fulfilment or sale of digital goods with
the manual decision endpoint. A real store needs a separate Telegram Stars
integration, verified callbacks, reconciliation, refunds and compliance.

## Deployment and configuration

1. Use a dedicated checkout pinned to the reviewed Git commit, on a host with
   maintained Docker Engine/Compose. Allocate approximately 1.3 GiB **in
   addition to** the OS, proxy and unrelated workloads; confirm spare memory
   and disk before the pilot. Use a dedicated Docker project and volume.
2. Copy `.env.example` to `.env` and set permission 0600. Configure a separate
   test BotFather token, a root HTTPS Mini App URL, numeric pilot/admin IDs.
   Generate **two distinct** independent URL-safe passwords with
   `openssl rand -hex 32`. Put them in `REDIS_PASSWORD` (app role) and
   `REDIS_ADMIN_PASSWORD` (operator). Never commit or print configuration,
   run bare `docker compose config` on screen, pass passwords in shell
   arguments, or share docker access with untrusted users.
3. Run `docker compose config --quiet`; check the reviewed settings. Compose
   refuses empty pilot/token/password configuration. Compose supplies the
   app role DSN and only the app secret to API/bot; operator credentials stay
   in Redis. Do not expose port 6379. The storage network holds only Redis and
   authorized app containers; ports for API are loopback-only.
4. Before upgrading an existing deployment, make and verify a full offline
   backup (below). This branch retains `telegram-shop:v1:` data format and
   existing keys. The first legacy MVP without a pending index must be
   migrated/reconciled explicitly before use. Do not assume missing rows don't
   exist. Existing orders/idempotency records are never discarded.
5. Start only after approval and resource checks:
   `docker compose up --build -d --wait redis api`. For the synthetic/local
   staging step use a fake token; do not start a polling bot with it. Verify
   `curl --fail http://127.0.0.1:8000/healthz`, root static UI, unauthenticated
   `/api/products` returns 401, and `/dev-preview` returns 404.
6. Install the host TLS reverse proxy from
   [deploy/nginx.conf.example](../deploy/nginx.conf.example); replace
   domain/certificate and host port, run `nginx -t`, reload only after the
   certificate is valid. The template includes request/body/connection limits,
   no access logs, and a private health endpoint. Confirm only 80/443
   (and restricted SSH) are publicly reachable. Change the mapping if port 8000
   is occupied; never bind the API directly to a public interface. If behind a
   CDN, configure trusted real-IP sources rather than trusting arbitrary XFF.
7. With a real test-only token and consent, start exactly one polling process
   (`docker compose up -d bot`). Open Mini App from a permitted test account.
   Verify permitted and denied accounts, expired initData, create/retry/history,
   two simultaneous creates, admin review, cancellation by reject, no payments
   and status after Redis restart. Test on all target Telegram clients; clients
   without Web Locks can view the catalog/history but checkout/discard fails
   closed to avoid duplicate orders. No polling bot was started in CI.

## Limits and failure model

- Compose enforces a closed pilot (`PILOT_USER_IDS`, plus `ADMIN_IDS`).
  Up to 200 IDs in each list. Unknown accounts in a closed pilot are ignored by the bot rather than generating Telegram responses. Local development may leave the pilot list empty.
  initData is checked **before** body parsing; 16 KiB raw body cap, ten-second
  receive deadline, strict JSON, duplicate credentials rejected; signed
  initData is a bearer credential until expiry. Do not log or forward it.
- `MAX_ORDERS_PER_USER` (1–100, default 100) counts all retained orders, not
  only pending. `MAX_PENDING_ORDERS` (1–10,000, default 1,000) bounds the
  global pending queue. Both checks are watched atomically, robust to parallel
  API requests. A previously accepted idempotency key still resolves when at
  capacity. A terminal decision frees pending capacity but not lifetime user
  capacity. The app does not silently expire idempotency records or recycle
  user capacity. For a small pilot, limit admission and stop/reconcile at
  capacity; a privacy-aware archive/retention lifecycle is a future task.
- Redis has a 128 MiB maxmemory, noeviction, persistent named volume, AOF
  everysec and a 512 MiB container limit for rewrite/fork headroom. It may
  reject writes when full; do not switch to eviction or routinely flush data. The API can start when only the write probe fails with OOM, keeping order history and exact idempotent retries readable. Readiness remains 503 until the storage can write; auth/ACL/startup connection errors still fail closed.
  Filesystem/storage overhead is outside Redis maxmemory; monitor the volume.
  Configure Redis/Linux memory-overcommit and host capacity as appropriate.
- The restricted ACL role can operate only the app key namespace and commands;
  anonymous login and destructive administration are denied. Redis 7.4 AOF
  replay internally uses the default user permissions: the default user is
  `off` but retains internal command/key permissions. Removing those
  permissions can silently drop transactional AOF records at restore; this
  exact regression is tested. Redis is not reachable outside its dedicated
  network. A compromise of API/bot still grants app-key access and bot token;
  Docker root/administrator can read all secrets.
- API health is an authenticated Redis PING plus fixed expiring write probe;
  it detects ACL/write/OOM failures but is not a proof of disk persistence or
  bot polling. Monitor Redis persistence status (`INFO persistence` as
  operator), memory, disk, restarts, CPU and API readiness independently.
  Check the bot externally with a real test user; a healthy host cannot prove
  that Telegram polling works. API access logs are disabled; use bounded safe
  aggregate metrics/logs with no initData, UUIDs, numeric IDs or tokens.
- Docker health checks mark unhealthy; `restart: unless-stopped` restarts
  exited processes, not merely unhealthy ones. Alert externally and investigate
  rather than blindly restarting or rebuilding. Failures after an uncertain
  network response are re-tried with the identical saved request/key. Completion or explicit discard atomically records a monotonically increasing checkout generation, so even a tab that has not received a storage event cannot mint a new key from a stale cart. Reopen the app and check history before starting a fresh cart if the generation changed. Keep old Mini App tabs closed during upgrade; clearing browser storage or running old JavaScript invalidates the local coordination guarantee.
- AOF everysec can lose recent acknowledged transactions after OS/power loss.
  This demo is not a zero-loss financial ledger. A restored older snapshot can
  roll back idempotency, so reconcile activity after its timestamp before
  reopening. Never reuse this storage model unchanged for real money.

## Backup and restore drill (maintenance window, dedicated volume only)

Order snapshots include Telegram IDs and order contents. Treat backups as
private; encrypt at rest and in transit, keep access restricted, assign a
retention period and test restores. Commands below affect only the reviewed
shop Compose project. Confirm `docker compose ps` and the selected project
before stopping; never run destructive volume commands on existing projects.
Stop writes before taking a filesystem archive; Redis 7 multipart AOF requires
the entire directory, not just one `.aof` file:

```bash
umask 077
mkdir -p backups
docker compose stop bot api redis
backup="backups/shop-$(date -u +%Y%m%dT%H%M%SZ).tar.gz"
docker compose run --rm --no-deps -T --entrypoint tar redis -C /data -czf - . > "$backup"
tar -tzf "$backup" >/dev/null
sha256sum "$backup" > "$backup.sha256"
# Verify in a NEW separate project/volume (never restore over live data).
sha256sum -c "$backup.sha256"
docker compose -p shop-restore run --rm --no-deps -T --entrypoint sh redis -ec \
  'test -z "$(ls -A /data)" && tar -C /data -xzf -' < "$backup"
docker compose -p shop-restore up -d --wait redis
docker compose -p shop-restore exec -T redis sh -ec \
  'REDISCLI_AUTH="$REDIS_ADMIN_PASSWORD" redis-cli --user operator DBSIZE'
docker compose -p shop-restore exec -T redis sh -ec \
  'REDISCLI_AUTH="$REDIS_ADMIN_PASSWORD" redis-cli --user operator INFO persistence'
# Verify counts and representative known orders/idempotency against the backup
# in isolation. No polling, production or public HTTP in the restore drill.
docker compose -p shop-restore stop redis
# Restart original only after verifying backup and deciding to reopen:
# docker compose up -d --wait redis api && docker compose up -d bot
```

The example creates a separate restore volume; remove it only after confirming
its identity and retention obligations. Never use `docker compose down -v`
on the original project. For a true disaster recovery, restore into a NEW
volume/project with the correct Redis version, verify all order/index states,
then explicitly switch service traffic during a maintenance window. Remember
that backup and Redis passwords are independent; regenerate ACLs from the
protected deployment secrets.

## Before moving beyond pilot

Blockers: live test-bot/Telegram WebView compatibility and delivery, monitored
backup/restore drill, data privacy/retention/export/deletion, actual service
resource sizing, external heartbeat and incident/runbook. Real payment work
must implement compliant XTR/Stars, server-side payment event verification,
idempotent fulfilment/refunds/reconciliation and durable storage. Open the
pilot only to allowlisted people; public checkout and payments are out of scope.
