// Run from apps/web after npm ci:
// npm install --prefix /separate/test-deps --ignore-scripts jsdom@26.1.0
// MEDIVAULT_DOM_TEST_ROOT=/separate/test-deps node --test tests/lab-review.test.mjs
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


import {createHash} from 'node:crypto';
const bytes='fictional laboratory document bytes';
const digest=createHash('sha256').update(bytes).digest('hex');
const ids=['11111111-1111-4111-8111-111111111111','22222222-2222-4222-8222-222222222222'];
const candidate=(id,n)=>({id,test_name:'Fictional measure '+n,value_numeric:n,unit:'u',date_of_test:null,source_row:'fictional row '+n});
const lab={...detail('older'),lab_review_state:'pending_review',lab_source_sha256:digest,lab_candidates:ids.map((id,i)=>candidate(id,i+1))};
const fieldsets=()=>[...dialog().querySelectorAll('fieldset')];
async function decision(i,action){
  await act(async()=>{const select=fieldsets()[i].querySelector('select');select.value=action;select.dispatchEvent(new window.Event('change',{bubbles:true}));});
}
function compareBox(){return dialog().querySelector('input[type=checkbox]');}
function finalButton(){return [...dialog().querySelectorAll('button')].find(b=>b.textContent.startsWith('Finalize review:'));}
async function resolveSources(calls,source=bytes){
  const files=calls.filter(c=>c.url.includes('/file?'));
  assert.ok(files.length>=1);
  await act(async()=>{
    files.forEach(c=>c.resolve({ok:true,status:200,blob:async()=>new Blob([source],{type:'application/pdf'})}));
    for(let i=0;i<25&&!dialog()?.querySelector('a[download]')&&!dialog()?.querySelector('[role=alert]');i++)await new Promise(r=>setTimeout(r,5));
  });
}
async function openReview(t,props=base,state=lab){
  const ctx=await setup(t,props);
  await ctx.click('older.pdf');
  await ctx.reply(ctx.calls[0],state);
  await ctx.click('Review lab measurements');
  return ctx;
}
async function clickFinalize(){
  await act(async()=>finalButton().click());
}
async function attest(){await act(async()=>compareBox().click());}
const post=(calls)=>calls.find(c=>c.options.method==='POST'&&c.url.includes('/lab-review'));
const detailCall=(calls)=>calls.filter(c=>c.url==='/reports/older?patient_id=A'&&c.options.method==='GET').at(-1);

test('matched original, explicit decisions and comparison send exact approved/rejected tuple',async t=>{
  const ctx=await openReview(t);
  assert.equal(compareBox().disabled,true);
  await resolveSources(ctx.calls);
  assert.ok(dialog().querySelector('a[download]'));
  assert.equal(compareBox().checked,false);
  await decision(0,'approve');assert.equal(compareBox().disabled,true);
  await decision(1,'reject');assert.equal(compareBox().disabled,false);
  assert.equal(finalButton().disabled,true);
  await attest();assert.equal(finalButton().disabled,false);
  await clickFinalize();
  const sent=post(ctx.calls);assert.ok(sent);const body=JSON.parse(sent.options.body);
  assert.deepEqual(body,{original_compared:true,source_sha256:digest,decisions:[
    {candidate_id:ids[0],action:'approve',corrected:{test_name:'Fictional measure 1',panel:null,value_numeric:'1',value_text:null,unit:'u',reference_range_low:null,reference_range_high:null,reference_range_text:null,date_of_test:null}},
    {candidate_id:ids[1],action:'reject',corrected:null}
  ]});
  await ctx.reply(sent,{lab_review_state:'reviewed',approved_count:1,rejected_count:1});
  await ctx.reply(detailCall(ctx.calls),{...lab,lab_review_state:'reviewed',values:[candidate(ids[0],1)]});
  assert.match(dialog().textContent,/1 approved measurements from 2 extraction candidates/);
  assert.match(dialog().textContent,/Other measurements may be missing/);
  assert.equal(button('Review lab measurements'),undefined);
});

test('source digest mismatch cannot authorize review even with all rows decided',async t=>{
  const ctx=await openReview(t);
  await resolveSources(ctx.calls,'mismatch bytes');
  assert.match(dialog().querySelector('[role=alert]').textContent,/does not match/);
  await decision(0,'reject');await decision(1,'reject');
  assert.equal(compareBox().disabled,true);assert.equal(finalButton().disabled,true);
  await clickFinalize();assert.equal(post(ctx.calls),undefined);
});

test('response loss forces fresh GET and does not resubmit; all-reject terminal review is valid',async t=>{
  const ctx=await openReview(t);await resolveSources(ctx.calls);
  await decision(0,'reject');await decision(1,'reject');await attest();await clickFinalize();
  const sent=post(ctx.calls);assert.equal(JSON.parse(sent.options.body).decisions.every(d=>d.corrected===null),true);
  await ctx.fail(sent);const read=detailCall(ctx.calls);assert.ok(read);
  await ctx.fail(read);
  assert.ok(button('Refresh review status'));assert.equal(finalButton().disabled,true);
  await ctx.click('Refresh review status');
  await ctx.reply(detailCall(ctx.calls),{...lab,lab_review_state:'reviewed',values:[]});
  assert.match(dialog().textContent,/0 approved measurements/);
  assert.equal(ctx.calls.filter(c=>c.options.method==='POST').length,1);
});
test('stale 409 refreshes changed extraction and resets every decision',async t=>{
  const ctx=await openReview(t);await resolveSources(ctx.calls);
  await decision(0,'reject');await decision(1,'reject');await attest();await clickFinalize();
  await act(async()=>post(ctx.calls).resolve({ok:false,status:409,headers:new Headers(),json:async()=>({detail:'stale'})}));
  await ctx.reply(detailCall(ctx.calls),{...lab,lab_source_sha256:'f'.repeat(64)});
  assert.ok(button('Review lab measurements'));await ctx.click('Review lab measurements');
  assert.match(dialog().textContent,/2 undecided/);assert.equal(compareBox().checked,false);
  assert.equal(ctx.calls.filter(c=>c.options.method==='POST').length,1);
});
test('same patient rights downgrade during original retrieval discards pending review',async t=>{
  const ctx=await openReview(t);
  await ctx.render({...base,patient:{...patient('A'),writable_scopes:[]}});
  await act(async()=>ctx.calls.filter(c=>c.url.includes('/file?')).forEach(c=>c.resolve({ok:true,status:200,blob:async()=>new Blob([bytes])})));
  assert.equal(dialog(),null);await ctx.click('older.pdf');await ctx.reply(ctx.calls.at(-1),lab);
  assert.equal(button('Review lab measurements'),undefined);assert.equal(post(ctx.calls),undefined);
});
test('missing digest and unavailable extraction never expose approval affordance',async t=>{
  const ctx=await setup(t,base);await ctx.click('older.pdf');await ctx.reply(ctx.calls[0],{...lab,lab_source_sha256:null,lab_review_state:'review_unavailable',values:[candidate(ids[0],1)]});
  assert.match(dialog().textContent,/Lab review unavailable/);assert.equal(button('Review lab measurements'),undefined);
  assert.equal(dialog().querySelector('.lab-result'),null);
});
test('invalid numeric tuple cannot submit after human compared flag',async t=>{
  const ctx=await openReview(t,base,{...lab,lab_candidates:[{...candidate(ids[0],1),unit:null}]});await resolveSources(ctx.calls);
  await decision(0,'approve');await attest();await clickFinalize();
  assert.match(dialog().querySelector('[role=alert]').textContent,/unit as printed/);assert.equal(post(ctx.calls),undefined);
});

test('acknowledged save with inconsistent GET remains reconciliation-only',async t=>{
  const ctx=await openReview(t);await resolveSources(ctx.calls);
  await decision(0,'reject');await decision(1,'reject');await attest();await clickFinalize();
  await ctx.reply(post(ctx.calls),{lab_review_state:'reviewed',approved_count:0,rejected_count:2});
  await ctx.reply(detailCall(ctx.calls),lab);
  assert.ok(button('Refresh review status'));assert.equal(finalButton().disabled,true);
  await ctx.click('Refresh review status');await ctx.reply(detailCall(ctx.calls),lab);
  assert.ok(button('Refresh review status'));assert.equal(ctx.calls.filter(c=>c.options.method==='POST').length,1);
});
test('422 clears comparison without marking reviewed',async t=>{
  const ctx=await openReview(t);await resolveSources(ctx.calls);
  await decision(0,'reject');await decision(1,'reject');await attest();await clickFinalize();
  await act(async()=>post(ctx.calls).resolve({ok:false,status:422,headers:new Headers(),json:async()=>({detail:'Invalid tuple'})}));
  assert.equal(compareBox().checked,false);assert.equal(finalButton().disabled,true);
  assert.match(dialog().querySelector('[role=alert]').textContent,/Invalid tuple/);
  assert.equal(ctx.calls.filter(c=>c.options.method==='POST').length,1);
});
test('reviewed marker missing source digest is not shown as approved',async t=>{
  const ctx=await setup(t,base);await ctx.click('older.pdf');
  await ctx.reply(ctx.calls[0],{...lab,lab_source_sha256:null,lab_review_state:'reviewed',values:[candidate(ids[0],1)]});
  assert.match(dialog().textContent,/Lab review unavailable/);
  assert.doesNotMatch(dialog().textContent,/Reviewed transcription/);
  assert.equal(dialog().querySelector('.lab-result'),null);
});
test('future measurement date does not send approved tuple',async t=>{
  const ctx=await openReview(t,base,{...lab,lab_candidates:[{...candidate(ids[0],1),date_of_test:'2099-12-31'}]});
  await resolveSources(ctx.calls);await decision(0,'approve');await attest();await clickFinalize();
  assert.match(dialog().querySelector('[role=alert]').textContent,/non-future/);
  assert.equal(post(ctx.calls),undefined);
});

test('lost POST and failed refresh cannot reopen cached pending review',async t=>{
  const ctx=await openReview(t);await resolveSources(ctx.calls);
  await decision(0,'reject');await decision(1,'reject');await attest();await clickFinalize();
  await ctx.fail(post(ctx.calls));await ctx.fail(detailCall(ctx.calls));
  await act(async()=>document.querySelector('[aria-label="Close dialog"]').click());
  assert.equal(dialog(),null);assert.equal(button('Review lab measurements'),undefined);
  await ctx.click('older.pdf');
  assert.equal(button('Review lab measurements'),undefined);
  await ctx.reply(detailCall(ctx.calls),lab);
  assert.ok(button('Review lab measurements'));await ctx.click('Review lab measurements');
  assert.equal(compareBox().checked,false);assert.match(dialog().textContent,/2 undecided/);
  assert.equal(ctx.calls.filter(c=>c.options.method==='POST').length,1);
});
test('acknowledged save remains locked across close and pending GET, until reviewed GET',async t=>{
  const ctx=await openReview(t);await resolveSources(ctx.calls);
  await decision(0,'reject');await decision(1,'reject');await attest();await clickFinalize();
  await ctx.reply(post(ctx.calls),{lab_review_state:'reviewed',approved_count:0,rejected_count:2});
  await ctx.fail(detailCall(ctx.calls));
  await act(async()=>document.querySelector('[aria-label="Close dialog"]').click());
  await ctx.click('older.pdf');await ctx.reply(detailCall(ctx.calls),lab);
  assert.equal(dialog(),null);assert.equal(button('Review lab measurements'),undefined);
  await ctx.click('older.pdf');await ctx.reply(detailCall(ctx.calls),{...lab,lab_review_state:'reviewed',values:[]});
  assert.match(dialog().textContent,/0 approved measurements/);
  assert.equal(ctx.calls.filter(c=>c.options.method==='POST').length,1);
});
test('lost response with different digest reviewed state only describes latest server state',async t=>{
  const ctx=await openReview(t);await resolveSources(ctx.calls);
  await decision(0,'reject');await decision(1,'reject');await attest();await clickFinalize();
  await ctx.fail(post(ctx.calls));
  await ctx.reply(detailCall(ctx.calls),{...lab,lab_review_state:'reviewed',lab_source_sha256:'e'.repeat(64),values:[candidate(ids[0],1)]});
  assert.match(document.body.textContent,/Latest saved review is displayed/);
  assert.doesNotMatch(document.body.textContent,/Only the selected, reviewed rows were added/);
  assert.match(dialog().textContent,/1 approved measurements/);
});
test('malformed candidate numeric or source metadata and coerced digest are unavailable safely',async t=>{
  const ctx=await setup(t,base);
  const ci='abcdef12-1111-4111-8111-111111111111';
  const originals=[
    {...lab,lab_candidates:[{...candidate(ids[0],1),value_numeric:{fake:1}}]},
    {...lab,lab_candidates:[{...candidate(ids[0],1),source_row:{fake:1}}]},
    {...lab,lab_candidates:[{...candidate(ids[0],1),review_reason:['bad']}]},
    {...lab,lab_candidates:[{...candidate(ids[0],1),value_numeric:Infinity}]},
    {...lab,lab_candidates:[candidate(ci,1),candidate(ci.toUpperCase(),2)]},
    {...lab,lab_source_sha256:[digest]},
    {...lab,document_kind:'prescription'},
  ];
  for(const source of originals){
    await ctx.click('older.pdf');await ctx.reply(ctx.calls.at(-1),source);
    assert.equal(button('Review lab measurements'),undefined);
    assert.match(dialog().textContent,/source is unavailable/);
    await act(async()=>document.querySelector('[aria-label="Close dialog"]').click());
  }
});
test('reviewed malformed clinical result or digest does not render reviewed badge or crash',async t=>{
  const ctx=await setup(t,base);
  for(const broken of [{values:null},{values:[{...candidate(ids[0],1),test_name:{oops:1}}]},{values:[{...candidate(ids[0],1),date_of_test:'abc'}]},{values:[candidate(ids[0],1)],lab_source_sha256:[digest]},{values:[{...candidate(ids[0],1),reference_range_low:10,reference_range_high:1}]},{values:[{...candidate(ids[0],1),date_of_test:'2099-01-01'}]},{values:[{...candidate(ids[0],1),value_numeric:0.00001}]},{values:[candidate(ids[0],1)],document_kind:'prescription'}]){
    await ctx.click('older.pdf');await ctx.reply(ctx.calls.at(-1),{...lab,lab_review_state:'reviewed',...broken});
    assert.match(dialog().textContent,/Lab review unavailable/);
    assert.doesNotMatch(dialog().textContent,/Reviewed transcription/);
    assert.equal(dialog().querySelector('.lab-result'),null);
    await act(async()=>document.querySelector('[aria-label="Close dialog"]').click());
  }
});
