# Shop MVP / VPS pilot hardening

## Requirements

- Demo catalog/confirmed status SHALL NOT imply receipt of real money or
  fulfilment. Deployed Compose SHALL require a numeric pilot allowlist.
  Administrators are separately allowlisted by Telegram numeric ID. The bot SHALL ignore commands from accounts outside a closed pilot.
- API initData SHALL authenticate and authorize before body parsing.
  Requests SHALL reject duplicate credentials, oversized or compressed
  bodies, ambiguous HMAC field boundaries, and malformed/non-JSON writes.
  Validation/errors SHALL NOT echo submitted input or credentials.
- Order admission SHALL check per-user retained-order and global pending
  limits inside the same watched transaction as creation. Exact idempotent
  retries SHALL remain resolvable even when at capacity; no automatic
  expiration or deletion of decisions/idempotency records.
- Browser checkout and manual discard SHALL share a per-user origin lock;
  unsupported locking or lock contention SHALL fail without generating or
  sending a new key. An atomic monotonic generation marker SHALL remain after completion or deliberate discard; a click captured under another generation SHALL fail even after the lock is free. Request timeout SHALL preserve the recovery record.
- Production persistence SHALL use a dedicated, password-authenticated
  Redis namespace role, bounded memory/noeviction, closed network and AOF.
  App role SHALL NOT execute destructive admin operations. A real
  stopped-copy/restore test SHALL verify exact persisted idempotency+decision
  and prohibit anonymous use. Health SHALL fail on rejected write. A maxmemory/noeviction OOM SHALL NOT prevent startup of read-only order/history access; authorization, invalid ACL and connectivity errors SHALL fail startup. New writes SHALL fail without evicting records; exact known idempotent retries may resolve while full.
- VPS docs SHALL cover backup + separate restoration, HTTPS reverse proxy,
  private health, monitoring and residual risks. Tests SHALL NOT send real
  Telegram traffic, activate payment providers or modify real data.

## Non-goals

Multi-tenant production shop, automatic legacy DB migration/import, real
digital fulfilment, actual Stars integration, zero-loss settlement, public
admission, automatic deletion or retention. These require explicit design,
operator and product approval.
