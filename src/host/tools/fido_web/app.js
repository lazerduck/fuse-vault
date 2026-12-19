'use strict';
const $ = id => document.getElementById(id);
let active;
// Fresh public inputs per page. Never serialize extension results or include
// them in the HTTP body, UI, logs, database or browser storage.
let inputs;
const comparisons = new Map();
function prfInputs() {
  if (!inputs) inputs = {
    first: crypto.getRandomValues(new Uint8Array(32)),
    second: crypto.getRandomValues(new Uint8Array(32))
  };
  return {eval: inputs};
}
async function readPrf(credential) {
  const prf = credential.getClientExtensionResults().prf;
  if (!prf?.results) return prf?.enabled ?
    'PRF enabled. Sign in to evaluate it.' :
    'No PRF result. Check browser and authenticator support.';
  const {first, second} = prf.results;
  const a = new Uint8Array(first), b = new Uint8Array(second);
  try {
    if (a.length !== 32 || b.length !== 32)
      return 'PRF check incomplete. Expected two 32-byte results.';
    if (a.every((v, i) => v === b[i])) return 'PRF check failed. Both inputs gave the same result.';
    return await Promise.all([a, b].map(async value => new Uint8Array(await crypto.subtle.digest('SHA-256', value))));
  } finally {
    a.fill(0);
    b.fill(0);
  }
}
function comparePrf(id, current) {
  if (typeof current === 'string') return current;
  const previous = comparisons.get(id);
  if (!previous) {
    comparisons.set(id, current);
    return 'Two distinct PRF results received. Sign in again with the same passkey to compare.';
  }
  const match = current.every((bytes, i) => bytes.every((v, j) => v === previous[i][j]));
  return match ? 'PRF check passed. Both results match the first use of this passkey.' :
    'PRF check failed. A result changed for the same passkey and inputs.';
}
$('prf').addEventListener('change', () => {
  comparisons.clear();
  inputs = undefined;
  $('prf-status').textContent = '';
});
const decode = s => Uint8Array.from(atob(s.replace(/-/g,'+').replace(/_/g,'/')), c => c.charCodeAt(0));
const encode = buffer => btoa(String.fromCharCode(...new Uint8Array(buffer))).replace(/\+/g,'-').replace(/\//g,'_').replace(/=+$/,'');
async function api(path, data) {
  const r = await fetch(path, data === undefined ? {} : {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
  const value = await r.json(); if (!r.ok) throw new Error(value.error || 'Request failed'); return value;
}
async function refresh() {
  const {accounts} = await api('/api/accounts'); $('accounts').replaceChildren();
  for (const a of accounts) { const li=document.createElement('li'); li.textContent=`${a.name} · ${a.credentials} credential(s)`; $('accounts').append(li); }
  if (!accounts.length) {const li=document.createElement('li');li.textContent='No accounts registered yet.';$('accounts').append(li);}
}
async function run(kind) {
  const checkPrf = $('prf').checked;
  active = new AbortController(); ['register','login','discover','prf'].forEach(id=>$(id).disabled=true); $('cancel').disabled=false;
  $('prf-status').textContent='';
  $('details').textContent=''; $('status').textContent='Waiting for your browser and device. Verify localhost on the device screen.';
  try {
    const options=await api(`/api/${kind}/begin`,{name:$('name').value}); const p=options.publicKey;
    p.challenge=decode(p.challenge); if(p.user)p.user.id=decode(p.user.id);
    for(const list of [p.excludeCredentials,p.allowCredentials])for(const c of list||[])c.id=decode(c.id);
    p.timeout=120000;
    if (checkPrf) p.extensions = {...p.extensions, prf: prfInputs()};
    const credential=await navigator.credentials[kind==='register'?'create':'get']({publicKey:p,signal:active.signal});
    const r=credential.response;
    const response={clientDataJSON:encode(r.clientDataJSON)};
    if(kind==='register'){response.attestationObject=encode(r.attestationObject);response.transports=r.getTransports?r.getTransports():['usb'];}
    else {response.authenticatorData=encode(r.authenticatorData);response.signature=encode(r.signature);response.userHandle=r.userHandle?encode(r.userHandle):null;}
    const current = checkPrf ? await readPrf(credential) : null;
    const result=await api(`/api/${kind}/complete`,{id:credential.id,rawId:encode(credential.rawId),type:credential.type,response,clientExtensionResults:{}});
    if (checkPrf) $('prf-status').textContent = comparePrf(credential.id, current);
    $('status').textContent=`${kind==='register'?'Registration':'Login'} verified for ${result.account}.`;
    $('details').textContent=JSON.stringify(result,null,2); await refresh();
  } catch(error){$('status').textContent=`${error.name}: ${error.message}`;}
  finally {active=null;['register','login','discover','prf'].forEach(id=>$(id).disabled=false);$('cancel').disabled=true;}
}
for(const kind of ['register','login','discover'])$(kind).addEventListener('click',()=>run(kind));
$('cancel').addEventListener('click',()=>active?.abort());
if(!window.PublicKeyCredential){$('status').textContent='WebAuthn is unavailable. Open this page at http://localhost:8000 in a supported browser.';['register','login','discover'].forEach(id=>$(id).disabled=true);}
refresh().catch(e=>$('status').textContent=e.message);
