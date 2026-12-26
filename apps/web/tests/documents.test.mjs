// Run from apps/web after npm ci:
// npm install --prefix /separate/test-deps --ignore-scripts jsdom@26.1.0
// MEDIVAULT_DOM_TEST_ROOT=/separate/test-deps node --test tests/documents.test.mjs
// Use a separate prefix so the application lockfile versions stay installed.
// Component-level tests: no browser automation, server listener, or real records.
import assert from 'node:assert/strict';
import {after, before, test} from 'node:test';
import React, {act} from 'react';
import {createRequire} from 'node:module';
import {resolve} from 'node:path';
const {JSDOM}=createRequire(resolve(process.env.MEDIVAULT_DOM_TEST_ROOT||'.','package.json'))('jsdom');
import {createServer} from 'vite';

let vite, Documents, createRoot;
before(async () => {
  vite = await createServer({envDir:false,server:{middlewareMode:true, hmr:false, ws:false},appType:'custom'});
  Documents = (await vite.ssrLoadModule('/src/views/Documents.jsx')).default;
});
after(async () => {await vite?.close();});

const patient = id => ({id,display_name:'Fictional patient '+id,writable_scopes:['documents','medications']});
const row = (id,status='complete') => ({
  id, original_filename:id+'.pdf', document_kind:'report', parsed_status:status,
  document_date:'2026-11-19',uploaded_at:'2026-11-20T12:00:00Z'
});
const detail = (id,status='complete') => ({
  ...row(id,status), extracted_text:'fictional extraction '+id, values:[]
});
const button = name => [...document.querySelectorAll('button')].find(b=>b.textContent.trim()===name);
const dialog = () => document.querySelector('dialog[open]');
const statuses = () => [...document.querySelectorAll('[role=status]')].map(e=>e.textContent).join(' ');

async function setup(t, props) {
  const dom = new JSDOM('<main id="root"></main>', {url:'http://localhost/'});
  const saved = {};
  for (const [key,value] of Object.entries({window:dom.window,document:dom.window.document,
    HTMLElement:dom.window.HTMLElement,HTMLDialogElement:dom.window.HTMLDialogElement,
    FormData:dom.window.FormData,IS_REACT_ACT_ENVIRONMENT:true})) {
    saved[key]=Object.getOwnPropertyDescriptor(globalThis,key);
    Object.defineProperty(globalThis,key,{value,writable:true,configurable:true});
  }
  dom.window.HTMLDialogElement.prototype.showModal = function(){this.setAttribute('open','');};
  dom.window.HTMLDialogElement.prototype.close = function(){this.removeAttribute('open');};
  createRoot ??= (await import('react-dom/client')).createRoot;
  const root=createRoot(document.querySelector('#root'));
  const originalFetch=globalThis.fetch;
  const calls=[];
  // Intentionally ignore AbortSignal: late success/failure must be suppressed
  // even if a transport completes after cancellation.
  globalThis.fetch=(url,options={})=>new Promise((resolve,reject)=>{
    calls.push({url,options,resolve,reject});
  });
  t.after(async()=>{
    await act(async()=>root.unmount());
    globalThis.fetch=originalFetch;
    for(const [key,value] of Object.entries(saved)){
      if(value)Object.defineProperty(globalThis,key,value);
      else delete globalThis[key];
    }
    dom.window.close();
  });
  async function render(next){await act(async()=>root.render(
    React.createElement(React.StrictMode,null,React.createElement(Documents,next))
  ));}
  async function click(name){const target=button(name);assert.ok(target,'missing button '+name);await act(async()=>target.click());}
  async function reply(call,data){assert.ok(call);await act(async()=>call.resolve({
    ok:true,status:200,json:async()=>data
  }));}
  async function fail(call){assert.ok(call);await act(async()=>call.reject(new Error('fictional network failure')));}
  await render(props);
  return {calls,render,click,reply,fail};
}
const base = {patient:patient('A'),rows:[row('older'),row('newer')],reload:async()=>{}};

test('latest open wins even when previous fetch ignores abort',async t=>{
  const {calls,click,reply}=await setup(t,base);
  await click('older.pdf');
  const loadingDuringOpen=statuses();
  const uploadDisabled=button('Upload document').disabled;
  await click('newer.pdf');
  assert.equal(calls.length,2);
  assert.equal(calls[1].url,'/reports/newer?patient_id=A');
  await reply(calls[1],detail('newer'));
  assert.match(dialog().textContent,/fictional extraction newer/);
  assert.doesNotMatch(statuses(),/Opening document/);
  await reply(calls[0],detail('older'));
  assert.match(dialog().textContent,/fictional extraction newer/);
  assert.doesNotMatch(dialog().textContent,/fictional extraction older/);
  assert.match(loadingDuringOpen,/Opening document/);
  assert.equal(uploadDisabled,true);
  assert.equal(calls[0].options.signal.aborted,true);
});

test('obsolete failure cannot replace current detail or current open failure',async t=>{
  const {calls,click,reply,fail}=await setup(t,base);
  await click('older.pdf');
  await click('newer.pdf');
  await reply(calls[1],detail('newer'));
  await fail(calls[0]);
  assert.match(dialog().textContent,/fictional extraction newer/);
  assert.equal(document.querySelector('[role=alert]'),null);
  await act(async()=>document.querySelector('[aria-label="Close dialog"]').click());
  await click('older.pdf');
  await fail(calls[2]);
  assert.match(document.querySelector('[role=alert]').textContent,/fictional network failure/);
  assert.equal(dialog(),null);
  assert.doesNotMatch(statuses(),/Opening document/);
  assert.equal(button('Upload document').disabled,false);
});

test('patient change cancels opening and removes old view state',async t=>{
  const {calls,click,render,reply}=await setup(t,base);
  await click('older.pdf');
  await render({patient:patient('B'),rows:[row('separate')],reload:base.reload});
  assert.equal(calls[0].options.signal.aborted,true);
  assert.doesNotMatch(document.body.textContent,/older\.pdf/);
  assert.doesNotMatch(statuses(),/Opening document/);
  await reply(calls[0],detail('older'));
  assert.equal(dialog(),null);
  await click('separate.pdf');
  assert.equal(calls[1].url,'/reports/separate?patient_id=B');
  await reply(calls[1],detail('separate'));
  assert.match(dialog().textContent,/fictional extraction separate/);
});

test('processing poll is sequential and late reply cannot reopen a closed detail',async t=>{
  t.mock.timers.enable({apis:['setTimeout']});
  const {calls,click,reply}=await setup(t,base);
  await click('older.pdf');
  await reply(calls[0],detail('older','processing'));
  assert.match(statuses(),/Reading this document/);
  await act(async()=>t.mock.timers.tick(2500));
  assert.equal(calls.length,2);
  await act(async()=>t.mock.timers.tick(7500));
  assert.equal(calls.length,2);
  await act(async()=>document.querySelector('[aria-label="Close dialog"]').click());
  assert.equal(calls[1].options.signal.aborted,true);
  await reply(calls[1],detail('older','complete'));
  assert.equal(dialog(),null);
  await act(async()=>t.mock.timers.tick(7500));
  assert.equal(calls.length,2);
});

test('processing poll reaches complete and then stops; extracted values remain unreviewed',async t=>{
  t.mock.timers.enable({apis:['setTimeout']});
  const {calls,click,reply}=await setup(t,base);
  await click('older.pdf');
  await reply(calls[0],detail('older','pending'));
  assert.match(statuses(),/Waiting to read this document/);
  await act(async()=>t.mock.timers.tick(2500));
  const parsed={...detail('older'),values:[{id:'value1',test_name:'Fictional analyte',value_numeric:1,
    unit:'unit',date_of_test:'2026-11-19'}]};
  await reply(calls[1],parsed);
  assert.match(dialog().textContent,/not human-reviewed/);
  assert.doesNotMatch(statuses(),/Waiting to read|Reading this document/);
  await act(async()=>t.mock.timers.tick(7500));
  assert.equal(calls.length,2);
});

test('read-only consent exposes original read and failed status, not write actions',async t=>{
  const readOnly={...patient('A'),writable_scopes:[]};
  const {calls,click,reply}=await setup(t,{...base,patient:readOnly});
  assert.equal(button('Upload document'),undefined);
  await click('older.pdf');
  await reply(calls[0],detail('older','failed'));
  assert.ok(button('Download original'));
  assert.equal(button('Retry extraction'),undefined);
  assert.equal(button('Delete'),undefined);
  assert.equal(button('Review medicines'),undefined);
  assert.match(dialog().textContent,/could not finish/);
});

test('in-flight retry does not reload a patient view after the patient changes',async t=>{
  let reloads=0;
  const {calls,click,reply,render}=await setup(t,{...base,reload:async()=>{reloads++;}});
  await click('older.pdf');
  await reply(calls[0],detail('older','failed'));
  await click('Retry extraction');
  assert.equal(calls[1].options.method,'POST');
  assert.equal(calls[1].url,'/reports/older/retry?patient_id=A');
  await act(async()=>document.querySelector('[aria-label="Close dialog"]').click());
  assert.ok(dialog());
  await render({patient:patient('B'),rows:[row('separate')],reload:async()=>{}});
  await reply(calls[1],{});
  assert.equal(reloads,0);
  assert.equal(dialog(),null);
});


test('list refresh is sequential even when the parent replaces rows mid-request',async t=>{
  t.mock.timers.enable({apis:['setTimeout']});
  let reloads=0,finish;
  const reload=()=>{reloads++;return new Promise(resolve=>{finish=resolve;});};
  const {render}=await setup(t,{...base,rows:[row('pending','pending')],reload});
  await act(async()=>t.mock.timers.tick(5000));
  assert.equal(reloads,1);
  await render({...base,rows:[row('pending','processing')],reload});
  await act(async()=>t.mock.timers.tick(5000));
  assert.equal(reloads,1);
  await act(async()=>finish());
  await act(async()=>t.mock.timers.tick(5000));
  assert.equal(reloads,2);
  await act(async()=>finish());
  await render({...base,rows:[row('pending','complete')],reload});
  await act(async()=>t.mock.timers.tick(10000));
  assert.equal(reloads,2);
});

test('a failed poll remains actionable and a later success removes only the poll error',async t=>{
  t.mock.timers.enable({apis:['setTimeout']});
  const {calls,click,reply,fail}=await setup(t,base);
  await click('older.pdf');
  await reply(calls[0],detail('older','processing'));
  await act(async()=>t.mock.timers.tick(2500));
  await fail(calls[1]);
  assert.match(dialog().querySelector('[role=alert]').textContent,/fictional network failure/);
  assert.match(statuses(),/Reading this document/);
  await act(async()=>t.mock.timers.tick(2500));
  await reply(calls[2],detail('older','complete'));
  assert.equal(dialog().querySelector('[role=alert]'),null);
  assert.doesNotMatch(statuses(),/Reading this document/);
});


test('same-patient downgrade closes open write dialogs rather than retaining stale permissions',async t=>{
  const {calls,click,reply,render}=await setup(t,base);
  await click('Upload document');
  assert.ok(dialog());
  const readOnly={...patient('A'),writable_scopes:[]};
  await render({...base,patient:readOnly});
  assert.equal(dialog(),null);
  assert.equal(button('Upload document'),undefined);
  await render(base);
  await click('older.pdf');
  await reply(calls[0],detail('older'));
  await click('Delete');
  assert.ok(button('Delete permanently'));
  await render({...base,patient:readOnly});
  assert.equal(dialog(),null);
  assert.equal(button('Delete permanently'),undefined);
});

test('same-patient medication-only downgrade closes the open review',async t=>{
  const {calls,click,reply,render}=await setup(t,base);
  await click('older.pdf');
  await reply(calls[0],detail('older'));
  await click('Review medicines');
  assert.match(dialog().textContent,/Review prescription medicines/);
  const docsOnly={...patient('A'),writable_scopes:['documents']};
  await render({...base,patient:docsOnly});
  assert.equal(dialog(),null);
  await click('newer.pdf');
  await reply(calls[calls.length-1],detail('newer'));
  assert.ok(dialog());
  assert.equal(button('Review medicines'),undefined);
  assert.ok(button('Delete'));
});
