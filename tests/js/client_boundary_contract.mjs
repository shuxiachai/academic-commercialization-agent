/* Native JS client contracts with fake fetch/storage; no sockets or keys. */
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const [scenario, argument] = process.argv.slice(2);
const credentials = { provider: "qwen", llmKey: "fixture-A", serperKey: "fixture-search" };
const requests = [];
const store = new Map();
globalThis.localStorage = { getItem: () => "fixture-operator", removeItem() {} };
globalThis.sessionStorage = {
  getItem: key => store.get(key) ?? null,
  setItem: (key, value) => store.set(key, value), removeItem: key => store.delete(key),
};
globalThis.fetch = async (url, options) => {
  requests.push({ url, options });
  return new Response('{}', { headers: { 'Content-Type': 'application/json' } });
};
const api = await import("../../web/static/js/api.js");

if (scenario === "credentials") {
  const { raw, valid, operation } = JSON.parse(argument);
  if (raw !== null) store.set('byok-credentials', raw);
  const call = () => operation === "run" ? api.startRun({ topic: "Fixture topic" })
    : operation === "resume" ? api.resumeRun("parent")
    : api.uploadPaper(new File(['%PDF-fixture'], 'fixture.pdf'));
  if (!valid) {
    await assert.rejects(Promise.resolve().then(call), err => err.code === 'invalid_byok'
      && !err.message.includes('fixture-secret'));
    assert.equal(requests.length, 0, "Corrupt BYOK must not buy an operator-billed request");
    // An explicit choice, not parsing failure, can switch to operator billing.
    api.setByok(null);
    await call();
    assert.equal(requests.at(-1).options.headers['X-Access-Code'], 'fixture-operator');
  } else {
    await call();
    const sent = requests[0].options.body;
    const expected = raw === null ? null : JSON.parse(raw);
    if (operation === 'pdf') assert.equal(sent.get('llm_api_key'), expected?.llmKey ?? null);
    else {
      const body = JSON.parse(sent);
      assert.equal(body.llm_api_key, expected?.llmKey);
      assert.equal(body.llm_provider, expected?.provider);
      assert.equal(body.serper_api_key, expected?.serperKey);
    }
  }
  assert.equal(requests.length, 1);
} else if (scenario === "setter") {
  api.setByok(credentials);
  assert.throws(() => api.setByok({}), err => err.code === 'invalid_byok');
  assert.deepEqual(api.getByok(), credentials, "Rejected changes cannot erase the current payer");
} else if (["read_timeout", "body_timeout", "report_pdf_timeout"].includes(scenario)) {
  let expire, timeoutMs, cleared = false;
  const originalSet = globalThis.setTimeout, originalClear = globalThis.clearTimeout;
  globalThis.setTimeout = (callback, ms) => { timeoutMs = ms; expire = callback; return 41; };
  globalThis.clearTimeout = id => { assert.equal(id, 41); cleared = true; };
  try {
    globalThis.fetch = (url, options) => new Promise((resolve, reject) => {
      if (scenario === 'report_pdf_timeout') assert.equal(url, '/api/runs/fixture/report.pdf');
      else assert.ok(url.includes('/progress?since=7'));
      if (scenario === 'body_timeout') resolve({ ok: true, status: 200,
        headers: { get: () => 'application/json' }, json: () => new Promise((yes, no) => {
          options.signal.addEventListener('abort', () => no(new Error('aborted body')));
        }) });
      else options.signal.addEventListener('abort', () => reject(new Error('aborted fixture')));
    });
    const pending = scenario === 'report_pdf_timeout' ? api.getReportPdf('fixture') : api.getProgress('fixture', 7);
    assert.equal(timeoutMs, scenario === 'report_pdf_timeout' ? 120000 : 15000,
      scenario === 'report_pdf_timeout' ? 'A stalled PDF read must have a finite, measured deadline'
        : 'A stalled progress read must have the documented finite deadline');
    await Promise.resolve();  // Let the response headers enter the body reader.
    expire();
    await assert.rejects(pending, err => scenario === 'body_timeout' ? err.message === 'aborted body' : err.status === 0);
    assert.ok(cleared, 'Read timeout must release its timer');
    // Only reads get a deadline, never a paid request with unknown acceptance.
    globalThis.fetch = async (url, options) => {
      assert.equal(options.signal, undefined);
      return new Response('{}', { headers: { 'Content-Type': 'application/json' } });
    };
    await api.startRun({ topic: 'Fixture paid boundary' });
  } finally { globalThis.setTimeout = originalSet; globalThis.clearTimeout = originalClear; }
} else if (scenario === "result_read_timeout") {
  // #664 and #818: run-result and main-page reads share a 15-second bound;
  // a stall before or after headers reaches callers as network_unreachable.
  const reads = {
    health: ['/health', () => api.health()],
    listSamples: ['/api/samples', () => api.listSamples()],
    sampleScores: ['/api/samples/fixture/scores', () => api.sampleScores('fixture')],
    authConfig: ['/api/auth/config', () => api.authConfig()],
    me: ['/api/auth/me', () => api.me()],
    savedKeys: ['/api/auth/keys', () => api.savedKeys()],
    getQuota: ['/api/quota', () => api.getQuota()],
    getFeedback: ['/api/runs/fixture/feedback', () => api.getFeedback('fixture')],
    adminAccounts: ['/api/admin/accounts', () => api.adminAccounts()],
    adminBackups: ['/api/admin/backups', () => api.adminBackups()],
    adminFunnel: ['/api/admin/funnel?days=7', () => api.adminFunnel(7)],
    getRun: ['/api/runs/fixture', () => api.getRun('fixture')],
    getReport: ['/api/runs/fixture/report?view=display', () => api.getReport('fixture')],
    getArtifact: ['/api/runs/fixture/draft', () => api.getArtifact('fixture', 'draft')],
    getDecision: ['/api/runs/fixture/decision', () => api.getDecision('fixture')],
  };
  const originalSet = globalThis.setTimeout, originalClear = globalThis.clearTimeout;
  try {
    for (const [name, [path, read]] of Object.entries(reads)) {
      for (const stall of ['headers', 'body']) {
        let expire, timeoutMs, cleared = false;
        globalThis.setTimeout = (callback, ms) => { timeoutMs = ms; expire = callback; return 41; };
        globalThis.clearTimeout = id => { assert.equal(id, 41); cleared = true; };
        globalThis.fetch = (url, options) => new Promise((resolve, reject) => {
          assert.equal(url, path);
          if (stall === 'body') resolve({ ok: true, status: 200,
            headers: { get: () => 'application/json' }, json: () => new Promise((yes, no) => {
              options.signal.addEventListener('abort', () => no(new Error('aborted body')));
            }) });
          else options.signal.addEventListener('abort', () => reject(new Error('aborted fixture')));
        });
        const pending = read();
        assert.equal(timeoutMs, 15000, `${name} must have the documented finite deadline`);
        await Promise.resolve();  // Let the response headers enter the body reader.
        expire();
        await assert.rejects(pending, err => err.code === 'network_unreachable' && err.status === 0,
          `${name} stalled at the ${stall} must reach its caller as an unreachable server`);
        assert.ok(cleared, `${name} must release its timer`);
      }
      // A read that settles clears its timer too, and hands back the body.
      let cleared = false;
      globalThis.setTimeout = () => 41;
      globalThis.clearTimeout = id => { assert.equal(id, 41); cleared = true; };
      globalThis.fetch = async () => new Response('{"fixture":true}', { headers: { 'Content-Type': 'application/json' } });
      assert.deepEqual(await read(), { fixture: true });
      assert.ok(cleared, `${name} that settles must release its timer`);
    }
    // Paid requests, run mutations, the upload and the PDF export do not use
    // this 15-second read timer. Run mutations have their own write deadline;
    // paid submissions still pass no signal at all.
    globalThis.setTimeout = (callback, ms) => { assert.notEqual(ms, 15000, 'No run-result bound on a paid or unbounded request'); return 41; };
    globalThis.fetch = async (url, options) => {
      if (url.includes('?intent=')) assert.ok(options.signal, `${url} must use its write deadline`);
      else if (!url.endsWith('/report.pdf')) assert.equal(options.signal, undefined, `${url} must pass no signal`);
      return new Response(url.endsWith('/report.pdf') ? 'pdf' : '{}',
        { headers: { 'Content-Type': url.endsWith('/report.pdf') ? 'application/pdf' : 'application/json' } });
    };
    await api.startRun({ topic: 'Fixture paid boundary' });
    await api.resumeRun('fixture');
    await api.uploadPaper(new File(['%PDF-fixture'], 'fixture.pdf'));
    await api.cancelRun('fixture');
    await api.deleteRun('fixture');
    await api.getReportPdf('fixture');
  } finally { globalThis.setTimeout = originalSet; globalThis.clearTimeout = originalClear; }
} else if (scenario === "write_timeout") {
  // Account and run writes end after 20 seconds as an unreachable server, so each
  // handler shows its message and gives its control back.
  const originalTimeout = AbortSignal.timeout;
  const writes = {
    login: ['/api/auth/login', () => api.login('a@example.test', 'fixture-password')],
    register: ['/api/auth/register', () => api.register('a@example.test', 'fixture-password')],
    checkAccess: ['/api/access/check', () => api.checkAccess('fixture-code')],
    forgotPassword: ['/api/auth/password/forgot', () => api.forgotPassword('a@example.test')],
    resendVerification: ['/api/auth/verify/resend', () => api.resendVerification()],
    setNotify: ['/api/auth/notify', () => api.setNotify(true)],
    changePassword: ['/api/auth/password', () => api.changePassword('old-fixture', 'new-fixture')],
    deleteAccount: ['/api/auth/delete-account', () => api.deleteAccount('fixture-password')],
    removeSavedKeys: ['/api/auth/keys', () => api.removeSavedKeys()],
    cancelRun: ['/api/runs/fixture?intent=cancel', () => api.cancelRun('fixture')],
    deleteRun: ['/api/runs/fixture?intent=delete', () => api.deleteRun('fixture')],
  };
  try {
    for (const [name, [path, write]] of Object.entries(writes)) {
      let controller, deadlineMs;
      AbortSignal.timeout = ms => { deadlineMs = ms; controller = new AbortController(); return controller.signal; };
      globalThis.fetch = (url, options) => new Promise((resolve, reject) => {
        assert.equal(url, path);
        assert.ok(options.signal, `${name} must pass a signal`);
        options.signal.addEventListener('abort', () => reject(new Error('aborted fixture')));
      });
      const pending = write();
      assert.equal(deadlineMs, 20000, `${name} must end after 20 seconds`);
      controller.abort();
      await assert.rejects(pending, err => err.code === 'network_unreachable' && err.status === 0,
        `${name} that gets no answer must reach its caller as an unreachable server`);
    }
    // The boot keeps its own, shorter bound on the same check.
    let deadlineMs;
    AbortSignal.timeout = ms => { deadlineMs = ms; return originalTimeout.call(AbortSignal, ms); };
    globalThis.fetch = async () => new Response('{}', { headers: { 'Content-Type': 'application/json' } });
    await api.checkAccess('', { timeoutMs: 15000 });
    assert.equal(deadlineMs, 15000);
    // A write that answers in time is unchanged, with its method and body.
    const sent = [];
    globalThis.fetch = async (url, options) => {
      sent.push({ url, options });
      return new Response('{}', { headers: { 'Content-Type': 'application/json' } });
    };
    await api.changePassword('old-fixture', 'new-fixture');
    await api.removeSavedKeys();
    await api.cancelRun('fixture');
    await api.deleteRun('fixture');
    assert.deepEqual(sent.slice(2).map(({url, options}) => [url, options.method]), [
      ['/api/runs/fixture?intent=cancel', 'DELETE'], ['/api/runs/fixture?intent=delete', 'DELETE'],
    ]);
    assert.equal(sent[0].options.method, 'POST');
    assert.deepEqual(JSON.parse(sent[0].options.body), { current_password: 'old-fixture', new_password: 'new-fixture' });
    assert.equal(sent[0].options.headers['Content-Type'], 'application/json');
    assert.equal(sent[1].options.method, 'DELETE');
  } finally { AbortSignal.timeout = originalTimeout; }
} else if (scenario === "send_feedback_timeout") {
  // #835: sendFeedback ends after 15 seconds and reaches callers as network_unreachable.
  const originalAbortTimeout = AbortSignal.timeout;
  try {
    let timeoutMs, controller;
    AbortSignal.timeout = (ms) => {
      timeoutMs = ms;
      controller = new AbortController();
      return controller.signal;
    };
    globalThis.fetch = (url, options) => new Promise((resolve, reject) => {
      assert.equal(url, '/api/runs/fixture/feedback');
      assert.equal(options.method, 'POST');
      assert.equal(options.signal, controller.signal);
      options.signal.addEventListener('abort', () => reject(new Error('aborted fixture')));
    });
    const pending = api.sendFeedback('fixture', { changed_view: true, part: 'verdict' });
    assert.equal(timeoutMs, 15000, 'sendFeedback must have a 15-second deadline');
    controller.abort();
    await assert.rejects(pending, err => err.code === 'network_unreachable' && err.status === 0,
      'sendFeedback stalled past its deadline must reach its caller as network_unreachable');

    let settleTimeoutMs;
    AbortSignal.timeout = (ms) => {
      settleTimeoutMs = ms;
      return new AbortController().signal;
    };
    globalThis.fetch = async (url, options) => {
      assert.equal(url, '/api/runs/fixture/feedback');
      assert.equal(options.method, 'POST');
      return new Response('{"recorded":true}', { headers: { 'Content-Type': 'application/json' } });
    };
    assert.deepEqual(await api.sendFeedback('fixture', { changed_view: true, part: null }), { recorded: true });
    assert.equal(settleTimeoutMs, 15000);
  } finally { AbortSignal.timeout = originalAbortTimeout; }
} else if (scenario.startsWith("poll_")) {
  const timers = [], connections = [], updates = [], errors = [], done = [], cursors = [];
  let response, reject;
  const context = vm.createContext({
    api: { getProgress: (id, cursor) => { cursors.push(cursor); return new Promise((yes, no) => { response = yes; reject = no; }); } },
    setTimeout: fn => { timers.push(fn); return 1; }, clearTimeout: () => timers.splice(0),
    connections, updates, errors, done, t: k => k,
  });
  vm.runInContext(fs.readFileSync(new URL('../../web/static/js/run.js', import.meta.url), 'utf8')
    .replace(/^import .*;\r?\n/gm, '').replace(/export /g, ''), context);
  const handle = vm.runInContext(`follow('fixture', {
    onConnection: x => connections.push(x), onUpdate: x => updates.push(x),
    onError: x => errors.push(x), onDone: x => done.push(x) })`, context);
  const flush = () => new Promise(resolve => setImmediate(resolve));
  const progress = { state: 'running', steps: [], steps_next_cursor: 4 };
  if (scenario === 'poll_missing') {
    reject({ status: 404 }); await flush();
    assert.equal(connections.at(-1).state, 'missing');
    assert.equal(errors.length, 1); assert.equal(timers.length, 0); assert.equal(done.length, 0);
  } else if (scenario === 'poll_stop') {
    handle.stop(); response(progress); await flush();
    assert.deepEqual([connections.length, updates.length, timers.length], [0, 0, 0]);
  } else {
    if (scenario === 'poll_recovery') {
      response(progress); await flush(); timers.shift()();
    }
    for (let i = 0; i < 3; i++) {
      reject({ status: 0 }); await flush();
      assert.equal(connections.at(-1).state, 'stale');
      assert.equal(connections.at(-1).lastSuccessAt === null, scenario !== 'poll_recovery');
      assert.equal(errors.length, 0); assert.equal(done.length, 0);
      assert.equal(timers.length, 1); timers.shift()();
    }
    response({ ...progress, state: 'completed' }); await flush();
    assert.equal(connections.at(-1).state, 'connected');
    assert.equal(done.length, 1); assert.equal(timers.length, 0);
    assert.ok(updates.every(p => ['running', 'completed'].includes(p.state)));
    assert.ok(cursors.slice(1).every(c => c === (scenario === 'poll_recovery' ? 4 : 0)));
  }
} else throw new Error(`Unknown scenario ${scenario}`);
console.log(`PASS ${scenario}`);
