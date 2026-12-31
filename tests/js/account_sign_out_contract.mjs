/* Real client modules, two documents, queued storage events, no sockets. */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const kind = process.argv[2];
const source = fs.readFileSync(new URL('../../web/static/js/api.js', import.meta.url), 'utf8')
  .replace(/^export /gm, '');
const disk = new Map([['session-token', 'session-A']]);
const tabs = [], queue = [], writes = [];
let denied = null;
function tab() {
  const events = [], requests = [];
  const storage = {
    getItem(key) { if (denied === 'read') throw Error('denied'); return disk.get(key) ?? null; },
    setItem(key, value) {
      if (denied === 'write') throw Error('denied');
      writes.push([key, value]);
      const oldValue = disk.get(key) ?? null;
      disk.set(key, String(value));
      if (oldValue !== String(value)) emit(key, oldValue, String(value));
    },
    removeItem(key) {
      if (denied === 'remove') throw Error('denied');
      const oldValue = disk.get(key) ?? null;
      disk.delete(key);
      if (oldValue !== null) emit(key, oldValue, null);
    },
  };
  function emit(key, oldValue, newValue) {
    for (const peer of tabs) if (peer.storage !== storage) {
      queue.push(() => peer.dispatch({ key, oldValue, newValue, storageArea: peer.storage }));
    }
  }
  const context = vm.createContext({
    localStorage: storage, sessionStorage: { getItem: () => null },
    addEventListener: (type, fn) => { assert.equal(type, 'storage'); events.push(fn); },
    fetch: (url, options) => new Promise(resolve => requests.push({ url, options, resolve })),
    AbortController, AbortSignal, setTimeout, clearTimeout,
  });
  vm.runInContext(source, context);
  vm.runInContext('globalThis.signOuts = 0; onAccountSignOut(() => { signOuts++; })', context);
  const entry = { storage, requests, run: code => vm.runInContext(code, context),
    dispatch: event => events.forEach(fn => fn(event)) };
  tabs.push(entry);
  return entry;
}
const a = tab(), b = tab();
assert.equal(a.run('getSessionToken()'), 'session-A');
assert.equal(b.run('getSessionToken()'), 'session-A');
function flush() { while (queue.length) queue.shift()(); }
function exit() { a.run('setSessionToken(null); announceAccountSignOut()'); }

if (kind === 'same_session' || kind === 'other_session') {
  if (kind === 'other_session') {
    b.run("setSessionToken('session-B')");
    a.run("setSessionToken('session-A')");
  }
  flush();
  exit(); flush();
  assert.equal(b.run('signOuts'), kind === 'same_session' ? 1 : 0);
  assert.equal(b.run('getSessionToken()'), kind === 'same_session' ? 'session-A' : 'session-B',
    'The app drains paid replies before clearing its selected credential');
  assert.equal(disk.has('signed-out'), false, 'The pulse leaves no persistent mark');
  assert.ok(writes.filter(([key]) => key === 'signed-out').every(([, value]) =>
    !value.includes('session-') && !value.includes('@')), 'The pulse carries no identity');
} else if (kind === 'server_ended') {
  const asked = a.run('me()');
  a.requests[0].resolve(new Response('{}', { status: 401 }));
  await assert.rejects(asked, err => err.code === 'session_ended');
  flush();
  assert.equal(b.run('signOuts'), 0, 'Expiry preserves the composer');
  assert.equal(b.run('sessionChangedElsewhere()'), true);
} else if (kind === 'replacement') {
  a.run("setSessionToken('session-B')"); flush();
  assert.equal(b.run('signOuts'), 0);
  assert.equal(b.run('sessionChangedElsewhere()'), true);
  const asked = b.run('me()');
  assert.equal(b.requests[0].options.headers.Authorization, 'Bearer session-A');
  b.requests[0].resolve(new Response('{}', { status: 401 }));
  await assert.rejects(asked, err => err.code === 'session_ended');
  assert.equal(disk.get('session-token'), 'session-B', 'Rechecking A cannot erase B');
} else if (kind === 'new_selection') {
  a.run('setSessionToken(null)'); flush();
  b.run("setSessionToken('session-B')");
  a.run('announceAccountSignOut()'); flush();
  assert.equal(b.run('signOuts'), 0, 'A delayed pulse cannot end a newer local selection');
} else if (kind === 'late_pulse') {
  a.run('setSessionToken(null)'); flush();
  const asked = b.run('me()');
  b.requests[0].resolve(new Response('{}', { status: 401 }));
  await assert.rejects(asked, err => err.code === 'session_ended');
  a.run('announceAccountSignOut()'); flush();
  assert.equal(b.run('signOuts'), 1, 'A concurrent 401 cannot swallow an explicit exit');
} else if (kind === 'clear_storage') {
  disk.clear();
  b.dispatch({ key: null, oldValue: null, newValue: null, storageArea: b.storage });
  assert.equal(b.run('sessionChangedElsewhere()'), true);
  assert.equal(b.run('signOuts'), 0, 'Clearing storage is not explicit account sign-out');
} else {
  denied = kind.replace('_denied', '');
  assert.ok(['read', 'write', 'remove'].includes(denied));
  exit(); flush();
  assert.equal(a.run('getSessionToken()'), null, 'Local fallback never resurrects the token');
  assert.equal(b.run('signOuts'), 0, 'A failed storage operation cannot invent a peer removal');
  assert.doesNotThrow(() => b.run('sessionChangedElsewhere()'));
}
console.log(`PASS ${kind}`);
