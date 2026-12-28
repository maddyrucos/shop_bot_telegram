// Local persistence only. Telegram user ID is a storage namespace, never proof
// of identity. The API independently verifies signed initData on every request.
const PREFIX = 'telegram-shop:pending-checkout:v1:';
const PRODUCT_ID = /^[a-z0-9][a-z0-9_-]{0,63}$/;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function checkoutScope(initData) {
  // Read the same raw user field the server will authenticate. The untrusted
  // value is only a local storage namespace; it cannot grant API permissions.
  try {
    const userFields = new URLSearchParams(initData).getAll('user');
    if (userFields.length !== 1) return null;
    const userId = JSON.parse(userFields[0]).id;
    return Number.isSafeInteger(userId) && userId > 0 ? `${PREFIX}${userId}` : null;
  } catch { return null; }
}
export function cartItems(cart) {
  const items = Object.entries(cart).map(([product_id, quantity]) => ({product_id, quantity}));
  return validateItems(items);
}
function validateItems(items) {
  if (!Array.isArray(items) || items.length < 1 || items.length > 30) throw new Error('Некорректная корзина.');
  const seen = new Set();
  for (const item of items) {
    if (!item || Object.keys(item).length !== 2 || typeof item.product_id !== 'string' || !PRODUCT_ID.test(item.product_id) || seen.has(item.product_id) ||
        !Number.isInteger(item.quantity) || item.quantity < 1 || item.quantity > 99) {
      throw new Error('Некорректная корзина.');
    }
    seen.add(item.product_id);
  }
  return items.map(({product_id, quantity}) => ({product_id, quantity}))
    .sort((a,b) => a.product_id < b.product_id ? -1 : a.product_id > b.product_id ? 1 : 0);
}
export function pendingCart(pending) {
  return Object.fromEntries(pending.items.map(({product_id, quantity}) => [product_id, quantity]));
}
export function readCheckout(storage, scope) {
  if (!scope) throw new Error('Не удалось определить локальный профиль Telegram. Откройте магазин заново.');
  const raw = storage.getItem(scope);
  if (raw === null) return {generation: 0, pending: null};
  try {
    const record = JSON.parse(raw);
    // Recover the old two-field pending record without losing its key.
    const legacy = record && Object.keys(record).length === 2 && 'key' in record && 'items' in record;
    const generation = legacy ? 0 : record?.generation;
    const pending = legacy ? record : record?.pending;
    if (!legacy && (!record || Object.keys(record).length !== 2 || !('pending' in record))) throw new Error();
    if (!Number.isSafeInteger(generation) || generation < 0) throw new Error();
    if (pending === null) return {generation, pending};
    if (!pending || Object.keys(pending).length !== 2 || typeof pending.key !== 'string' || !UUID.test(pending.key)) throw new Error();
    return {generation, pending: {key: pending.key, items: validateItems(pending.items)}};
  } catch {
    throw new Error('Не удалось прочитать сохранённый заказ. Не создавайте новый заказ до проверки истории.');
  }
}
export function readPending(storage, scope) {
  return readCheckout(storage, scope).pending;
}
function writeCheckout(storage, scope, record) {
  const raw = JSON.stringify(record);
  storage.setItem(scope, raw);
  if (storage.getItem(scope) !== raw) throw new Error('Не удалось сохранить состояние заказа.');
}
// Caller holds the same Web Lock for preparation and completion. Generation
// is captured by the rendered cart, not read anew when its click arrives.
export function prepareCheckout(storage, scope, cart, expectedKey, expectedGeneration, newKey = () => crypto.randomUUID()) {
  const {generation, pending: existing} = readCheckout(storage, scope);
  if (generation !== expectedGeneration || (existing?.key ?? null) !== (expectedKey ?? null)) {
    throw new Error('Состояние заказа изменилось. Проверьте историю.');
  }
  if (existing) return existing; // exact previous payload, even if catalog/cart changed
  const pending = {key: newKey(), items: cartItems(cart)};
  if (typeof pending.key !== 'string' || !UUID.test(pending.key)) throw new Error('Не удалось создать ключ заказа.');
  writeCheckout(storage, scope, {generation, pending});
  return pending;
}
export function clearPending(storage, scope, expectedKey) {
  const {generation, pending} = readCheckout(storage, scope);
  if (!pending || pending.key !== expectedKey || generation >= Number.MAX_SAFE_INTEGER) {
    throw new Error('Состояние заказа изменилось. Проверьте историю.');
  }
  // One atomic localStorage write: retain a tombstone after completion/discard,
  // otherwise a delayed click from another tab could mint another key.
  const next = {generation: generation + 1, pending: null};
  writeCheckout(storage, scope, next);
  return next.generation;
}

// Both checkout and deliberate recovery discard use this same cross-tab lock.
// Do not queue a fresh cart behind another tab's completed order: the stale
// click could otherwise create a different idempotency key after cleanup.
export async function withCheckoutLock(locks, scope, task) {
  if (!scope || typeof locks?.request !== 'function') {
    throw new Error('В этом клиенте недоступна безопасная блокировка заказа.');
  }
  return locks.request(scope, {ifAvailable:true}, lock => {
    if (!lock) throw new Error('Заказ уже обрабатывается в другом окне. Проверьте историю.');
    return task();
  });
}
