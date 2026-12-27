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
export function readPending(storage, scope) {
  if (!scope) throw new Error('Не удалось определить локальный профиль Telegram. Откройте магазин заново.');
  const raw = storage.getItem(scope);
  if (raw === null) return null;
  try {
    const pending = JSON.parse(raw);
    if (!pending || Object.keys(pending).length !== 2 || typeof pending.key !== 'string' || !UUID.test(pending.key)) throw new Error();
    return {key: pending.key, items: validateItems(pending.items)};
  } catch {
    throw new Error('Не удалось прочитать сохранённый заказ. Не создавайте новый заказ до проверки истории.');
  }
}
export function prepareCheckout(storage, scope, cart, expectedKey = null, newKey = () => crypto.randomUUID()) {
  const existing = readPending(storage, scope);
  if (expectedKey && existing?.key !== expectedKey) throw new Error('Состояние заказа изменилось. Проверьте историю.');
  if (existing) return existing; // exact previous payload, even if catalog/cart changed
  const pending = {key: newKey(), items: cartItems(cart)};
  if (typeof pending.key !== 'string' || !UUID.test(pending.key)) throw new Error('Не удалось создать ключ заказа.');
  storage.setItem(scope, JSON.stringify(pending));
  const saved = readPending(storage, scope);
  if (!saved) throw new Error('Не удалось сохранить заказ перед отправкой.');
  return saved; // re-read in case another tab just saved a pending request
}
export function clearPending(storage, scope, expectedKey) {
  const saved = readPending(storage, scope);
  if (saved && saved.key !== expectedKey) throw new Error('Другой заказ ожидает подтверждения. Обновите приложение.');
  storage.removeItem(scope);
  if (readPending(storage, scope)) throw new Error('Не удалось очистить сохранённый заказ.');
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
