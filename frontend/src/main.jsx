import React, { useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import './styles.css';
import {checkoutScope, readCheckout, pendingCart, prepareCheckout, clearPending, withCheckoutLock} from './checkout.js';

const telegram = window.Telegram?.WebApp;
const initData = telegram?.initData || '';
// Parsing the raw payload here selects only the local storage namespace.
const scope = checkoutScope(initData);
function restoredCheckout() {
  try { return {...readCheckout(window.localStorage, scope), error: ''}; }
  catch (error) { return {pending: null, generation: null, error: initData ? 'Не удалось сохранить или прочитать локальный заказ. Оформление отключено; проверьте историю или откройте приложение заново.' : ''}; }
}
const statusLabels = {
  pending: 'Ожидает подтверждения', pending_payment: 'Ожидает подтверждения',
  awaiting_payment: 'Ожидает подтверждения', paid: 'Подтверждён', confirmed: 'Подтверждён',
  rejected: 'Отклонён', cancelled: 'Отменён',
};
function money(amount, currency) {
  return new Intl.NumberFormat('ru-RU', { style: 'currency', currency: currency || 'RUB' }).format(amount / 100);
}
async function request(path, options = {}) {
  const controller = new AbortController();
  const timer = setTimeout(()=>controller.abort(), 15000);
  try {
  const response = await fetch(`/api${path}`, {
    ...options,
    headers: { 'X-Telegram-Init-Data': initData, ...options.headers },
    cache: 'no-store',
    signal: controller.signal,
  });
  if (!response.ok) {
    if (response.status === 401 || response.status === 403) throw new Error('Сессия истекла. Закройте приложение и откройте его снова через Telegram.');
    if (response.status === 429) throw new Error('Достигнут лимит тестовых заказов. Обратитесь к администратору.');
    if (response.status === 409) throw new Error('Заказ уже изменился. Обновите список заказов перед повторной попыткой.');
    throw new Error('Не удалось выполнить запрос. Попробуйте ещё раз.');
  }
  return await response.json();
  } finally { clearTimeout(timer); }
}
function Icon({ name }) {
  const paths = { bag: <><path d="M5 8h14l1 13H4L5 8Z"/><path d="M9 10V6a3 3 0 0 1 6 0v4"/></>, catalog: <><rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/></>, orders: <><rect x="5" y="3" width="14" height="18" rx="2"/><path d="M9 8h6M9 12h6M9 16h4"/></>, refresh: <><path d="M20 7v5h-5M4 17v-5h5"/><path d="M19 11a7 7 0 0 0-12-5M5 13a7 7 0 0 0 12 5"/></> };
  return <svg viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{paths[name]}</svg>;
}
function Order({ order }) {
  let date = new Date(order.created_at);
  return <article className="order">
    <div className="order-heading"><div><div className="eyebrow">Заказ № {order.id.slice(0, 8)}</div><h3>{money(order.total_minor, order.currency)}</h3></div><span className={`badge ${order.status}`}>{statusLabels[order.status] || order.status}</span></div>
    {!Number.isNaN(date.valueOf()) && <p className="muted">{date.toLocaleString('ru-RU')}</p>}
    <ul className="order-items">{(order.items || []).map((item, index) => <li key={item.product_id || index}>{item.name || item.product_name || item.product_id} <b>× {item.quantity}</b></li>)}</ul>
    {order.payment_instructions && ['pending','pending_payment','awaiting_payment'].includes(order.status) && <div className="instructions"><strong>Ручная проверка</strong><p>{order.payment_instructions}</p></div>}
  </article>;
}
function App() {
  const [initial] = useState(restoredCheckout);
  const [pending, setPending] = useState(initial.pending);
  const [generation, setGeneration] = useState(initial.generation);
  const [storageError, setStorageError] = useState(initial.error);
  const [confirmDiscard, setConfirmDiscard] = useState(false);
  const [page, setPage] = useState(initial.pending ? 'cart' : 'catalog');
  const [products, setProducts] = useState([]);
  const [category, setCategory] = useState('Все');
  const [cart, setCart] = useState(() => initial.pending ? pendingCart(initial.pending) : {});
  const [orders, setOrders] = useState([]);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const checkoutLock = useRef(false);
  const requestSequence = useRef(0);
  const summary = products.filter(product => cart[product.id]);
  const quantity = Object.values(cart).reduce((sum, value) => sum + value, 0);
  const currency = summary[0]?.currency || products[0]?.currency || 'RUB';
  const total = summary.reduce((sum, product) => sum + product.price_minor * cart[product.id], 0);
  const categories = ['Все', ...new Set(products.map(product => product.category))];
  const visible = category === 'Все' ? products : products.filter(product => product.category === category);
  const missingProducts = pending && pending.items.some(item => !products.some(p => p.id === item.product_id));
  useEffect(() => { telegram?.ready(); telegram?.expand(); }, []);
  useEffect(() => {
    function sync(event) {
      if (event.key !== scope && event.key !== null) return;
      if (checkoutLock.current) return;
      const restored = restoredCheckout();
      setStorageError(restored.error); setPending(restored.pending); setGeneration(restored.generation);
      if (restored.pending) {setCart(pendingCart(restored.pending)); setPage('cart');}
      else setCart({});
    }
    window.addEventListener('storage',sync);
    return () => window.removeEventListener('storage',sync);
  }, []);
  async function load(target) {
    const sequence = ++requestSequence.current;
    setBusy(true); setError('');
    try {
      if (target === 'catalog' || target === 'cart') {
        const result = await request('/products');
        if (sequence === requestSequence.current) setProducts(result.products);
      }
      if (target === 'orders') {
        const result = await request('/orders');
        if (sequence === requestSequence.current) setOrders(result.orders);
      }
    } catch (problem) { if (sequence === requestSequence.current) setError(problem.message); }
    finally { if (sequence === requestSequence.current) setBusy(false); }
  }
  useEffect(() => { if (initData) void load(page); else setBusy(false); }, [page]);
  function changeQuantity(id, amount) {
    if (checkoutLock.current || pending || storageError) return;
    setCart(current => {
      const next = { ...current };
      const updated = Math.max(0, Math.min(99, (next[id] || 0) + amount));
      if (updated) next[id] = updated; else delete next[id];
      return next;
    });
  }
  async function checkout() {
    if (checkoutLock.current || (!pending && !summary.length) || storageError) return;
    checkoutLock.current = true; setSubmitting(true); setError(''); setConfirmDiscard(false);
    async function send() {
      let saved;
      try {
        saved = prepareCheckout(window.localStorage, scope, cart, pending?.key, generation);
        setPending(saved); setCart(pendingCart(saved));
      } catch (problem) {
        setStorageError('Не удалось надёжно сохранить ключ заказа. Запрос не отправлен. Проверьте историю заказов и откройте приложение заново.');
        return;
      }
      try {
        const result = await request('/orders', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({items:saved.items, idempotency_key:saved.key})});
        const order = result.order || result;
        if (!order || typeof order.id !== 'string' || !order.id) throw new Error('Не удалось подтвердить результат запроса.');
        // Clear only once the server returned an order. If local cleanup fails,
        // the saved key is retained and a retry is still the exact same request.
        setGeneration(clearPending(window.localStorage, scope, saved.key));
        setOrders(prev => [order, ...prev.filter(o => o.id !== order.id)]); setCart({}); setPending(null); setPage('orders');
      } catch (problem) { setError(problem.message + ' Заказ мог быть создан. Ключ сохранён; повтор восстановит тот же заказ, не создавая новый.'); }
    }
    try {
      await withCheckoutLock(navigator.locks, scope, send);
    } catch (problem) { setError(problem.message + ' Проверьте историю заказов и повторите сохранённый заказ.'); }
    finally { checkoutLock.current = false; setSubmitting(false); }
  }
  async function discardCheckout() {
    if (!pending || checkoutLock.current || !confirmDiscard) return;
    checkoutLock.current = true; setSubmitting(true);
    try {
      await withCheckoutLock(navigator.locks, scope, () => {
        setGeneration(clearPending(window.localStorage, scope, pending.key));
        setPending(null); setCart({}); setError(''); setConfirmDiscard(false); setPage('orders');
      });
    } catch (problem) {
      setError(problem.message + ' Сохранённый заказ не очищен.');
    } finally { checkoutLock.current = false; setSubmitting(false); }
  }
  if (!initData) return <main className="shell locked"><div className="hero"><span className="brand-mark"><Icon name="bag"/></span><div className="eyebrow">TELEGRAM SHOP</div><h1>Магазин<br/>в Telegram</h1><p>Откройте приложение кнопкой магазина в боте. Для каталога и заказов нужна проверенная Telegram-сессия.</p></div><div className="empty"><Icon name="bag"/><h2>Откройте через Telegram</h2><p>Приложение не принимает искусственные данные входа.</p></div></main>;
  return <main className="shell">
    <header className="top"><span className="brand-mark"><Icon name="bag"/></span><div><div className="eyebrow">TELEGRAM SHOP</div><strong>Мой магазин</strong></div><span className="demo-chip">DEMO</span></header>
    <div className="content">
      {page === 'catalog' && <><section className="hero"><div className="eyebrow">КАТАЛОГ</div><h1>Выберите<br/>что-нибудь<br/>особенное.</h1><p>Пробный каталог и тестовые заказы. Реальные списания отключены.</p></section><div className="section-heading"><h2>Товары</h2><span className="muted">{visible.length} поз.</span></div><div className="filters" aria-label="Категории">{categories.map(c => <button key={c} className={category===c?'active':''} onClick={() => setCategory(c)}>{c}</button>)}</div></>}
      {page !== 'catalog' && <div className="section-heading page-heading"><div><div className="eyebrow">МАГАЗИН</div><h1>{page==='cart'?'Корзина':'Мои заказы'}</h1></div><button className="icon-button" aria-label="Обновить" disabled={busy || submitting} onClick={() => load(page)}><Icon name="refresh"/></button></div>}
      {storageError && <div role="alert" className="alert">{storageError}</div>}
      {pending && page !== 'cart' && <div className="instructions"><strong>Есть неподтверждённый запрос заказа.</strong><p>Чтобы избежать повторного заказа, сначала восстановите его.</p><button className="primary" onClick={()=>setPage('cart')}>Восстановить заказ</button></div>}
      {error && <div role="alert" className="alert">{error}<button onClick={() => load(page)} disabled={busy || submitting}>Обновить</button></div>}
      {busy && <div className="loading" role="status">Загрузка…</div>}
      {page === 'catalog' && !busy && <section className="grid">{visible.map((product, index) => <article className="card" key={product.id}><div className={`product-art art-${index%4}`}>{product.image ? <img src={product.image} alt="" loading="lazy"/> : <span aria-hidden="true">{['✳','◈','✦','●'][index%4]}</span>}<small>{product.category}</small></div><div className="card-body"><h3>{product.name}</h3><p>{product.description}</p><div className="card-footer"><strong>{money(product.price_minor, product.currency)}</strong><button className="add" disabled={!!pending || !!storageError || submitting} aria-label={`Добавить ${product.name}`} onClick={() => changeQuantity(product.id,1)}>+{cart[product.id] ? ` ${cart[product.id]}` : ''}</button></div></div></article>)}</section>}
      {page === 'cart' && !busy && <>{!summary.length && !pending ? <div className="empty"><Icon name="bag"/><h2>Корзина пуста</h2><p>Добавьте товары из каталога.</p><button className="primary" onClick={()=>setPage('catalog')}>К каталогу</button></div> : <><div className="cart-list">{summary.map(p => <article className="cart-item" key={p.id}><div><h3>{p.name}</h3><p>{money(p.price_minor,p.currency)}</p></div><div className="stepper"><button aria-label={`Убрать ${p.name}`} disabled={submitting || !!pending || !!storageError} onClick={()=>changeQuantity(p.id,-1)}>−</button><span>{cart[p.id]}</span><button aria-label={`Добавить ${p.name}`} disabled={submitting || !!pending || !!storageError || cart[p.id]>=99} onClick={()=>changeQuantity(p.id,1)}>+</button></div></article>)}</div><section className="checkout"><div><span>Итого</span><strong>{missingProducts ? "—" : money(total,currency)}</strong></div>{missingProducts && <p>Некоторые товары отсутствуют в текущем каталоге. Повторный запрос использует точный сохранённый состав.</p>}<p>Цена рассчитывается сервером. Оплата тестовая: не переводите деньги и не вводите платёжные данные.</p><button className="primary" disabled={submitting || !!storageError || (!pending && summary.some(p=>p.currency!==currency))} onClick={checkout}>{submitting?'Проверяем заказ…':pending?'Восстановить заказ':'Оформить заказ'}</button>{pending && <div className="instructions pending-note"><strong>Заказ мог уже быть создан.</strong><p>Сначала повторите сохранённый запрос или проверьте историю заказов. Отказ от восстановления не отменяет созданный заказ.</p><button className="secondary" disabled={submitting} onClick={()=>setPage('orders')}>Проверить историю</button>{confirmDiscard ? <><p>Новый заказ может оказаться дублем. Продолжайте только после проверки истории.</p><button className="secondary" disabled={submitting} onClick={discardCheckout}>Понимаю риск, сбросить сохранённый запрос</button><button className="secondary" onClick={()=>setConfirmDiscard(false)}>Вернуться</button></> : <button className="secondary" disabled={submitting} onClick={()=>setConfirmDiscard(true)}>Отказаться от восстановления</button>}</div>}</section></>}</>}
      {page === 'orders' && !busy && <section className="order-list">{orders.length ? orders.map(order => <Order key={order.id} order={order}/>) : <div className="empty"><Icon name="orders"/><h2>Пока нет заказов</h2><p>Оформите заказ, чтобы проверить процесс.</p></div>}</section>}
    </div>
    <nav className="bottom" aria-label="Навигация">{[['catalog','Каталог'],['cart','Корзина'],['orders','Заказы']].map(([key,title])=><button key={key} className={page===key?'selected':''} aria-current={page===key?'page':undefined} disabled={submitting} onClick={()=>setPage(key)}><span className="nav-icon"><Icon name={key==='cart'?'bag':key}/>{key==='cart'&&quantity>0&&<b>{quantity}</b>}</span>{title}</button>)}</nav>
  </main>;
}
createRoot(document.getElementById('root')).render(<App/>);
