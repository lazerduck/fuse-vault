// Exercise the actual localhost page code, using synthetic WebAuthn results.
// No browser, network requests, keys, or connected device are needed.
'use strict';
const assert = require('node:assert/strict');
const {webcrypto} = require('node:crypto');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');
const html = readFileSync(join(__dirname, '../tools/fido_web/index.html'), 'utf8');
const app = readFileSync(join(__dirname, '../tools/fido_web/app.js'), 'utf8');
const controls = {};
for (const [,id] of html.matchAll(/id="([^"]+)"/g)) {
  controls[id] = {value: 'Alice', checked: false, addEventListener(type, fn) { this[type] = fn; },
    append() {}, replaceChildren() {}};
}
let extension = {}, inputs, sends = 0, accept = true;
const response = value => ({ok: true, json: async () => value});
async function fetch(path, {body}) {
  if (path === '/api/accounts') return response({accounts: []});
  if (path.endsWith('/begin')) return response({publicKey: {challenge: 'AQ'}});
  const payload = JSON.parse(body);
  assert.deepEqual(payload.clientExtensionResults, {});
  assert(!body.includes('prf') && !body.includes('secret-marker'));
  sends++;
  if (!accept) return {ok: false, json: async () => ({error: 'unverified'})};
  return response({account: 'Alice'});
}
async function credential({publicKey}) {
  const salts = publicKey.extensions?.prf.eval;
  if (controls.prf.checked) {
    assert.equal(salts.first.length, 32);
    assert.equal(salts.second.length, 32);
    assert.notDeepEqual(salts.first, salts.second);
    if (inputs) assert.deepEqual(salts, inputs);
    inputs = salts;
  } else assert.equal(salts, undefined);
  return {id:'AQ',rawId:Uint8Array.of(1),type:'public-key',
    response:{clientDataJSON:[1],attestationObject:[2],authenticatorData:[3],signature:[4]},
    getClientExtensionResults: () => ({prf:extension, sentinel:'secret-marker'})};
}
const document = {getElementById:id => controls[id], createElement:() => ({})};
vm.runInNewContext(app, {fetch, document, window:{PublicKeyCredential:true},
  navigator:{credentials:{create:credential,get:credential}},
  crypto:webcrypto, AbortController, Uint8Array, atob, btoa});
const pair = (x,y) => ({results:{first:new Uint8Array(32).fill(x).buffer,
                                second:new Uint8Array(32).fill(y).buffer}});
async function run(kind, value, expected) {
  extension = value;
  const before = sends;
  await controls[kind].click();
  assert.equal(sends, before+1, controls.status.textContent);
  assert.match(controls['prf-status'].textContent, expected, controls.status.textContent);
  for (const buffer of Object.values(value.results || {}))
    assert(new Uint8Array(buffer).every(v => !v));
  assert(!controls.details.textContent.includes('secret-marker'));
}
(async () => {
  await run('register', {}, /^$/);
  controls.prf.checked = true;
  controls.prf.change();
  await run('register', {enabled:true}, /enabled/);
  await run('login', {}, /No PRF/);
  await run('login', pair(2,2), /failed/);
  accept = false;
  await run('login', pair(1,3), /^$/);
  accept = true;
  await run('login', pair(4,5), /again/);
  await run('discover', pair(4,5), /passed/);
  await run('login', pair(4,6), /failed/);
  await run('login', pair(4,5), /passed/);
  console.log('PRF comparison stays local and only remembers verified ceremonies');
})().catch(error => { console.error(error); process.exitCode = 1; });
