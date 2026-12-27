#!/bin/sh
# Render Redis ACLs from strong URL-safe secrets; do not print plaintext.
set -eu
validate() {
    case "$1" in ''|*[!A-Za-z0-9_-]*) return 1;; esac
    [ "${#1}" -ge 32 ]
}
if ! validate "${REDIS_PASSWORD:-}" || ! validate "${REDIS_ADMIN_PASSWORD:-}" ||
    [ "$REDIS_PASSWORD" = "$REDIS_ADMIN_PASSWORD" ]; then
    echo "Redis requires two distinct URL-safe passwords of at least 32 characters." >&2
    exit 1
fi
shop_hash=$(printf '%s' "$REDIS_PASSWORD" | sha256sum | cut -d ' ' -f1)
operator_hash=$(printf '%s' "$REDIS_ADMIN_PASSWORD" | sha256sum | cut -d ' ' -f1)
# Redis replays AOF transactions using an internal client associated with
# the default ACL user. Keep its command/key permissions while disabling login.
# Redis 7.4 otherwise logs NOPERM during replay and may silently lose orders.
printf 'user default off ~* &* +@all\n'
printf 'user shop on #%s ~telegram-shop:v1:* +ping +hello +select +client|setinfo +client|setname +get +mget +set +lpush +lrange +llen +type +exists +watch +unwatch +multi +exec +discard +zadd +zrange +zcard +zrem\n' "$shop_hash"
printf 'user operator on #%s ~* &* +@all\n' "$operator_hash"
