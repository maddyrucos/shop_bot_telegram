import { test } from 'node:test';
import assert from 'node:assert/strict';
import {checkoutScope, readCheckout, readPending, pendingCart, prepareCheckout, clearPending} from '../src/checkout.js';

const A='11111111-1111-4111-8111-111111111111';
const B='22222222-2222-4222-8222-222222222222';
const payload = id => new URLSearchParams({user:JSON.stringify({id, first_name:'Test'}),hash:'never-persist-this'}).toString();
function memory() { const data=new Map(); return {data,getItem:k=>data.get(k)??null,setItem:(k,v)=>data.set(k,v),removeItem:k=>data.delete(k)}; }

test('pending checkout persists before network, survives reload and retries exact cart and key',()=>{
 const storage=memory(),scope=checkoutScope(payload(123));
 const first=prepareCheckout(storage,scope,{foo:2,bar:1},null,0,()=>A);
 assert.deepEqual(first,{key:A,items:[{product_id:'bar',quantity:1},{product_id:'foo',quantity:2}]});
 assert.deepEqual(pendingCart(readPending(storage,scope)),{bar:1,foo:2});
 // New app instance/catalog change or retried network failure cannot generate a different key/cart.
 const restored=prepareCheckout(storage,checkoutScope(payload(123)),{other:99},A,0,()=>B);
 assert.deepEqual(restored,first);
 assert.doesNotMatch(JSON.stringify([...storage.data]),/never-persist-this|first_name|Test/);
 clearPending(storage,scope,A);
 assert.equal(readPending(storage,scope),null);
 const newOrder=prepareCheckout(storage,scope,{foo:2,bar:1},null,readCheckout(storage,scope).generation,()=>B);
 assert.equal(newOrder.key,B);
});
test('different Telegram accounts use different local storage keys; missing/invalid identity fails closed',()=>{
 const storage=memory(),scope=checkoutScope(payload(123));
 prepareCheckout(storage,scope,{foo:1},null,0,()=>A);
 assert.equal(readPending(storage,checkoutScope(payload(321))),null);
 for(const damaged of ['', 'user=invalid', 'user='+encodeURIComponent(JSON.stringify({id:'123'})), payload(-1), payload(Number.MAX_SAFE_INTEGER+1),payload(123)+'&user=%7B%22id%22%3A321%7D']){
  assert.equal(checkoutScope(damaged),null);
  assert.throws(()=>prepareCheckout(storage,checkoutScope(damaged),{foo:1},null,0,()=>B));
 }
});
test('storage errors, invalid records, and stale tabs never mint another key while retrying',()=>{
 const storage=memory(),scope=checkoutScope(payload(123));
 assert.throws(()=>prepareCheckout({...storage,setItem(){throw Error('quota');}},scope,{foo:1},null,0,()=>A));
 assert.throws(()=>prepareCheckout({...storage,setItem(){}},scope,{foo:1},null,0,()=>A));
 storage.setItem(scope,'{"key":"invalid","items":[]}');
 assert.throws(()=>prepareCheckout(storage,scope,{foo:1},null,0,()=>A));
 storage.removeItem(scope);
 assert.throws(()=>prepareCheckout(storage,scope,{foo:1},A,0,()=>B));
 prepareCheckout(storage,scope,{foo:1},null,0,()=>A);
 assert.throws(()=>clearPending(storage,scope,B));
 assert.equal(readPending(storage,scope).key,A);
 assert.throws(()=>prepareCheckout(storage,scope,{foo:1},B,0,()=>B));
 clearPending(storage,scope,A);
 assert.throws(()=>prepareCheckout(storage,scope,{foo:1},A,0,()=>B));
});

test('checkout/discard require a cross-tab lock and do not queue behind another checkout', async()=>{
 const {withCheckoutLock}=await import('../src/checkout.js');
 let held=false;
 const locks={async request(scope,opts,fn){
   assert.equal(opts.ifAvailable,true);
   if(held) return await fn(null);
   held=true;
   try{return await fn({name:scope});}finally{held=false;}
 }};
 let finish;
 const blocked=new Promise(resolve=>{finish=resolve;});
 const primary=withCheckoutLock(locks,'user-scope',()=>blocked);
 await assert.rejects(withCheckoutLock(locks,'user-scope',()=>assert.fail('stale tab submitted')),/другом окне/);
 finish('order');
 assert.equal(await primary,'order');
 await assert.rejects(withCheckoutLock(undefined,'user-scope',()=>assert.fail('unsafe request')),/блокировка/);
 assert.equal(await withCheckoutLock(locks,'user-scope',()=>42),42);
});


test('already rendered cart cannot submit after another tab completes and releases lock before storage events arrive', async()=>{
 const {withCheckoutLock}=await import('../src/checkout.js');
 const storage=memory(),scope=checkoutScope(payload(123));
 let held=false;
 const locks={async request(scope,opts,fn){
   if(held) return await fn(null);
   held=true;
   try{return await fn({name:scope});}finally{held=false;}
 }};
 // Both tabs rendered a fresh cart with no key and generation zero.
 const clickA=readCheckout(storage,scope), clickB=readCheckout(storage,scope);
 const submitted=[];
 async function submit(intent,key){
   return withCheckoutLock(locks,scope,()=>{
     const saved=prepareCheckout(storage,scope,{foo:1},intent.pending?.key,intent.generation,()=>key);
     submitted.push(saved.key); // API POST happens only after successful prepare
     clearPending(storage,scope,saved.key);
   });
 }
 await submit(clickA,A);
 // No lock is held now. Storage event delivery to B is deliberately delayed.
 await assert.rejects(submit(clickB,B),/изменилось/);
 assert.deepEqual(submitted,[A]);
 assert.deepEqual(readCheckout(storage,scope),{generation:1,pending:null});
 // A new cart on the refreshed generation can intentionally order again.
 await submit(readCheckout(storage,scope),B);
 assert.deepEqual(submitted,[A,B]);
 assert.equal(readCheckout(storage,scope).generation,2);
});

test('legacy pending data retained and completed marker written atomically; failed completion retains key',()=>{
 const storage=memory(),scope=checkoutScope(payload(123));
 const old={key:A,items:[{product_id:'foo',quantity:1}]};
 storage.setItem(scope,JSON.stringify(old));
 assert.deepEqual(readCheckout(storage,scope),{generation:0,pending:old});
 assert.deepEqual(prepareCheckout(storage,scope,{foo:8},A,0,()=>B),old);
 assert.throws(()=>clearPending({...storage,setItem(){throw Error('quota');}},scope,A));
 assert.deepEqual(readPending(storage,scope),old);
 assert.equal(clearPending(storage,scope,A),1);
 assert.throws(()=>prepareCheckout(storage,scope,{foo:1},null,0,()=>B),/изменилось/);
 assert.throws(()=>clearPending(storage,scope,A),/изменилось/);
});
