"""The browser's part in an account's saved keys: it keeps none.

The server half is tests/test_account_keys.py; the page's flows run in
tests/js/composer_contract.mjs (saved_keys). This file holds what is left:
the two small things the browser still stores about keys, the copy an earlier
design left behind, and the words.

For a few hours on 2026-11-15 (#407, #408) the key form kept a copy of an
account's keys in the browser's local storage. That made keys follow a
browser instead of an account, and put a credential on a disk. Nothing writes
that copy now, nothing reads it, and one left behind is removed.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "web" / "static" / "js"
LEFTOVER, DECLINED = "byok-remembered-v1", "byok-remember-off"

_HARNESS = r"""
const fs=require('node:fs'),vm=require('node:vm');
const input=JSON.parse(fs.readFileSync(0,'utf8'));
const local=new Map(Object.entries(input.local??{}));
let deny={read:false,write:false,remove:false};
const storage=(map,guarded)=>({
 getItem:k=>{if(guarded&&deny.read)throw Error('restricted');return map.get(k)??null;},
 setItem:(k,v)=>{if(guarded&&deny.write)throw Error('quota');map.set(k,String(v));},
 removeItem:k=>{if(guarded&&deny.remove)throw Error('remove denied');map.delete(k);},
});
const source=fs.readFileSync(input.root+'/web/static/js/api.js','utf8').replace(/^import .*;\r?\n/gm,'').replace(/export /g,'');
function tab(){
 const session=new Map();
 const ctx=vm.createContext({localStorage:storage(local,true),sessionStorage:storage(session,false),
  fetch:async()=>{throw Error('no request belongs here');},document:{}});
 vm.runInContext(source,ctx);
 const run=code=>{try{return {value:vm.runInContext(code,ctx)};}catch(err){return {error:err.code??err.message};}};
 return {run,session};
}
const out=[]; let current=tab();
for(const step of input.steps){
 if(step.tab){current=tab(); out.push({tab:true}); continue;}
 if(step.deny){deny={...deny,...step.deny}; out.push({deny:true}); continue;}
 const done=current.run(step.run);
 out.push({...done, local:Object.fromEntries(local), session:Object.fromEntries(current.session)});
}
process.stdout.write(JSON.stringify(out));
"""

KEYS = {"provider": "qwen", "llmKey": "fixture-llm", "search": "tavily", "searchKey": "fixture-search", "model": "qwen3.8-27b"}
J = json.dumps
NEW_TAB = {"tab": True}


def play(steps, local=None):
    node = shutil.which("node")
    assert node, "Node must execute the actual client; skipping loses the seam"
    done = subprocess.run([node, "-e", _HARNESS], capture_output=True, text=True, encoding="utf-8", timeout=30,
                          input=json.dumps({"root": ROOT.as_posix(), "steps": steps, "local": local or {}}), check=False)
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout)


def run(code):
    return {"run": code}


def test_a_copy_of_the_keys_left_in_the_browser_is_removed_and_never_read():
    left = {LEFTOVER: J({"owner": "a@example.org", "creds": KEYS})}
    out = play([run("getByok()"), run("discardBrowserKeys()"), run("getByok()"), NEW_TAB, run("getByok()")], local=left)
    assert out[0]["value"] is None, "Nothing gives the tab the keys of the copy"
    assert out[1]["value"] is True and out[1]["local"] == {}
    assert out[2]["value"] is None and out[4]["value"] is None
    # Removing what is not there succeeds; a browser that refuses says so.
    assert play([run("discardBrowserKeys()")])[0]["value"] is True
    out = play([{"deny": {"remove": True}}, run("discardBrowserKeys()")], local=left)
    assert out[1]["value"] is False
    # The functions that wrote and read the copy are gone, and nothing else names the slot.
    client = (JS / "api.js").read_text(encoding="utf-8")
    for gone in ("rememberByok", "restoreByok", "byokRemembered", "forgetByok", "rememberedSlot"):
        assert gone not in client, gone
    assert client.count(LEFTOVER) == 1 and "localStorage.removeItem(LEFTOVER_KEY)" in client
    for script in JS.glob("*.js"):
        if script.name != "api.js":
            assert LEFTOVER not in script.read_text(encoding="utf-8"), script.name


def test_saving_keys_in_the_tab_writes_nothing_that_outlives_it():
    saved, *_ = out = play([run(f"setByok({J(KEYS)})"), run("getByok()"), NEW_TAB, run("getByok()")])
    assert saved["local"] == {} and list(saved["session"]) == ["byok-credentials"]
    assert out[1]["value"] == KEYS and out[3]["value"] is None, "The tab's keys are the tab's"


def test_a_device_where_the_box_was_unticked_stays_unticked():
    """The box that saves keys to the account starts ticked. Someone who
    unticks it has decided, for this device: the form must not tick them back
    in next time, or their next save would store keys they declined to store.
    What records the decision is a mark with no key in it."""
    out = play([run("keySavingWanted()"), run("setKeySavingWanted(false)"), run("keySavingWanted()"), NEW_TAB,
                run("keySavingWanted()"), run("discardBrowserKeys()"), run("setByok(null)"), run("keySavingWanted()"),
                run("setKeySavingWanted(true)"), run("keySavingWanted()"), NEW_TAB, run("keySavingWanted()")])
    assert out[0]["value"] is True and out[0]["local"] == {}, "A browser that has said nothing: saved by default"
    assert out[2]["value"] is False and out[2]["local"] == {DECLINED: "1"}, "The mark says only that; it holds no key"
    assert out[4]["value"] is False, "...and a new tab knows it"
    assert out[7]["value"] is False and out[7]["local"] == {DECLINED: "1"}, "Signing out does not undo the decision"
    assert out[9]["value"] is True and out[9]["local"] == {} and out[11]["value"] is True, "Ticking it again does"


def test_a_browser_whose_storage_cannot_be_read_still_saves_to_the_account():
    """Saving to the account needs no browser storage, so there is nothing
    to decline there: the box is ticked. (When the box kept keys in the
    browser, unreadable storage meant it could keep none, and read as off.)"""
    out = play([{"deny": {"read": True}}, run("keySavingWanted()")])
    assert out[1]["value"] is True
    out = play([{"deny": {"write": True}}, run("setKeySavingWanted(false)"), {"deny": {"write": False}},
                run("keySavingWanted()")])
    assert "error" not in out[1] and out[3]["value"] is True, "A refused write of the mark is not an error in the page"


def test_the_page_asks_the_server_and_keeps_nothing():
    """The seams between the page and the account's keys."""
    app = (JS / "app.js").read_text(encoding="utf-8")
    client = (JS / "api.js").read_text(encoding="utf-8")
    # The three requests, and that saving sends the same fields a run would have carried.
    assert 'export const savedKeys = () => boundedRead("/api/auth/keys");' in client
    assert 'request("/api/auth/keys", { method: "DELETE", signal: AbortSignal.timeout(20000) });' in client
    save = client.split('export const saveKeys = (creds) => request("/api/auth/keys", {', 1)[1].split("});", 1)[0]
    assert "...json(byokBody(validateByok(creds)))," in save and 'method: "PUT",' in save
    # Whether the account has keys comes from its sign-in answer, before the page decides to ask for any.
    known = app.split("function applyAccountMode(me) {", 1)[1].split("\n}\n", 1)[0]
    assert "accountKeysSaved = me.keys_saved === true;" in known
    assert "function accountHasKeys() {\n  return accountKeysSaved || Boolean(api.getByok());\n}" in app
    # Every place that asked "does this account have keys" asks that, not "does this tab".
    for line in (
        "  const show = trialPays() && !accountHasKeys();",
        '  if (accountMode && !accountHasKeys() && !operatorPays() && !(operation === "run" && trialPays())) {',
        '  const onTrial = operation === "run" && !accountHasKeys() && trialPays();',
        # The preview's, outside its try since 2026-11-30: a cancelled preview says whose key it was on.
        "  const own = accountMode && accountHasKeys();",
        "      if (!accountHasKeys() && !operatorPays() && !trialPays()) await showGate(null, { keysOnly: true });",
        "        if (accountHasKeys() || operatorPays() || trialPays()) { finish(); return; }",
    ):
        assert line in app, line
    # A copy left by the earlier design is removed at boot and at sign-out; signing out removes nothing from the account.
    assert "i18n.apply();\n// A copy of an account's keys left in this browser by the earlier design.\napi.discardBrowserKeys();" in app
    out = app.split("async function exitCredentials() {", 1)[1].split("\n}\n", 1)[0]
    assert "const rememberedCleared = api.discardBrowserKeys();" in out and "removeSavedKeys" not in out
    assert "if (byokCleared && codeCleared && sessionCleared && receiptsCleared && rememberedCleared) {" in out
    # Saved keys leave the page: not in the tab's slot, not in the fields.
    saved = app.split("await api.saveKeys(creds);", 1)[1].split("finish();", 1)[0]
    for line in ("accountKeysSaved = true;", "api.setByok(null);", '$("#byok-llm-key").value = "";',
                 '$("#byok-search-key").value = "";'):
        assert line in saved, line
    # The box and the summary are in the form; the markup leaves the box unticked and both hidden.
    index = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    row = re.search(r'<div id="byok-save-row" hidden>.*?</div>', index, re.S)[0]
    assert '<input type="checkbox" id="byok-save">' in row and "checked" not in row
    assert 'data-i18n="byok_to_account"' in row and 'data-i18n="byok_to_account_note"' in row
    # The whole block: it has rows of its own inside it, up to the block for keys held in the tab.
    listed = re.search(r'<div class="gate__saved" id="byok-saved" hidden>.*?(?=<div class="gate__saved" id="byok-tab")',
                       index, re.S)[0]
    assert 'id="byok-saved-text"' in listed and 'id="byok-saved-remove" data-i18n="byok_saved_remove"' in listed
    # The one field in it holds a model name: it is not a key field and is never one.
    fields = re.findall(r"<input\b[^>]*>", listed)
    assert len(fields) == 1 and 'id="byok-saved-model"' in fields[0] and 'type="text"' in fields[0]
    assert "value=" not in fields[0]
    assert "byok-remember" not in index


@pytest.fixture(scope="module")
def strings():
    text = (JS / "i18n.js").read_text(encoding="utf-8")
    english, chinese = text.split('"Simplified Chinese": {', 1)

    def entry(table, key):
        return re.search(rf'^\s+{key}: "((?:[^"\\]|\\.)*)"', table, re.M)[1]

    return (lambda key: entry(english, key)), (lambda key: entry(chinese, key)), text


def test_the_saved_model_field_is_named_by_a_label_a_reader_can_see(strings):
    """Seen on production, 2026-12-09 (#913): the field had only an
    aria-label, so a sighted reader saw an unnamed box. "Change the model" on
    a failure page sends readers to exactly this field."""
    english, chinese, _ = strings
    index = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    labels = re.findall(r'<label\b[^>]*\bfor="byok-saved-model"[^>]*>(.*?)</label>', index, re.S)
    assert len(labels) == 1
    label = re.search(r'<label\b[^>]*\bfor="byok-saved-model"[^>]*>', index)[0]
    assert 'data-i18n="aria_saved_model"' in label and "hidden" not in label
    assert labels[0] == english("aria_saved_model") == "Model used with the saved keys"
    assert chinese("aria_saved_model") == "已保存 API Key 所用的模型"
    # The label is the field's accessible name: nothing on the field overrides it.
    field = re.search(r'<input\b[^>]*\bid="byok-saved-model"[^>]*>', index)[0]
    assert "aria-label" not in field and "aria-labelledby" not in field
    assert 'aria-describedby="byok-saved-model-kind"' in field
    css = (ROOT / "web" / "static" / "css" / "workbench.css").read_text(encoding="utf-8")
    rule = re.search(r"\.gate__saved-model-label \{([^}]*)\}", css)[1]
    assert "display: none" not in rule and "var(--text-sm)" in rule


def test_what_the_page_says_about_keys_is_what_happens_to_them(strings):
    """Every sentence said "this server never stores them". The keys are
    saved with the account now, and each of those sentences says so."""
    english, chinese, text = strings
    for key in ("account_sub", "account_sub_trial", "landing_pay_body", "byok_account_note", "byok_trial_note"):
        assert "saved with your account, encrypted" in english(key), key
        assert "加密保存到你的账号里" in chinese(key), key
    for stale in ("never stores them", "不会保存它们", "本服务器从不保存", "stay in this browser", "保存在这个浏览器",
                  "Remember these keys", "记住这些密钥", "byok_remember"):
        assert stale not in text, stale
    assert "you add them once" in english("account_sub") and "wherever you sign in" in english("account_sub")
    assert "you can remove them at any time" in english("landing_pay_body") and "随时可以删除" in chinese("landing_pay_body")
    # The box says what ticking and unticking do.
    for word in ("Saved with your account, encrypted", "wherever you sign in", "Untick to use them in this tab only",
                 "nothing is saved", "asked for again next time"):
        assert word in english("byok_to_account_note"), word
    for word in ("加密保存到你的账号里", "任何设备登录后都能直接使用", "取消勾选则只在当前标签页使用", "不会保存", "下次需要重新填写"):
        assert word in chinese("byok_to_account_note"), word
    # The summary has a place for each thing the server says, in both languages.
    for table in (english, chinese):
        for slot in ("{provider}", "{model}", "{llm}", "{search}", "{searchKey}"):
            assert slot in table("byok_saved_summary"), slot
    # The submit button keeps its own words: the box's strings must not take its key.
    assert english("byok_save") == "Save keys" and chinese("byok_save") == "保存 API Key"
    for table in text.split('"Simplified Chinese": {', 1):
        keys = re.findall(r"^    ([a-z0-9_]+): ", table, re.M)
        assert len(keys) == len(set(keys)), sorted(key for key in set(keys) if keys.count(key) > 1)
    # A visitor with keys alone has no account: that form still says the tab is all there is.
    assert "disappear from this browser when the tab closes" in english("byok_sub")
    # What the markup shows before the script runs is the same text.
    index = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    for key in ("landing_pay_body", "account_sub", "account_sub_trial", "byok_to_account", "byok_to_account_note"):
        assert f'data-i18n="{key}"' in index and english(key) in index, key


_KEY_FORM_HARNESS = r"""
import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";
import vm from "node:vm";

const input = JSON.parse(fs.readFileSync(0, "utf8"));
const root = input.root;
globalThis.localStorage = { getItem: () => null, setItem: () => {}, removeItem: () => {} };
globalThis.sessionStorage = { getItem: () => null, setItem: () => {}, removeItem: () => {} };
globalThis.document = { querySelectorAll: () => [], documentElement: {} };

const jsUrl = (name) => pathToFileURL(path.join(root, "web", "static", "js", name)).href;
const api = await import(jsUrl("api.js"));
const runView = await import(jsUrl("run.js"));
const i18n = await import(jsUrl("i18n.js"));
const { createLimitTracker, fieldMaxLength } = await import(jsUrl("field_limit.js"));
const formLink = await import(jsUrl("form_link.js"));
const toastSource = fs.readFileSync(path.join(root, "web", "static", "js", "toast.js"), "utf8").replace(/^export /gm, "");
const appSource = fs.readFileSync(path.join(root, "web", "static", "js", "app.js"), "utf8").replace(/^import .*;\r?\n/gm, "") + "\n" + toastSource;

function makeFixture(language) {
  i18n.setLanguage(language);
  const nodes = new Map();
  let focused = null;
  const makeNode = (id) => {
    const node = {
      id,
      hidden: false,
      disabled: false,
      checked: false,
      value: "",
      textContent: "",
      className: "",
      type: "",
      dataset: {},
      children: [],
      listeners: {},
      classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
      setAttribute() {},
      removeAttribute() {},
      getAttribute() { return null; },
      addEventListener(type, fn) { this.listeners[type] = fn; },
      removeEventListener() {},
      dispatchEvent() {},
      append(...items) { this.children.push(...items); },
      replaceChildren(...items) { this.children = [...items]; },
      reset() {},
      focus() { focused = this.id; },
      contains() { return false; },
      querySelector() { return null; },
      querySelectorAll() { return []; },
      closest() { return null; },
      style: {},
    };
    return node;
  };
  const get = (sel) => {
    const id = sel.startsWith("#") ? sel.slice(1) : sel;
    if (!nodes.has(id)) nodes.set(id, makeNode(id));
    return nodes.get(id);
  };
  const pending = [];
  const fakeFetch = (url, options) => new Promise((resolve) => pending.push({ url: String(url), options, resolve }));
  globalThis.fetch = fakeFetch;
  const doc = {
    querySelector: get,
    querySelectorAll: () => [],
    getElementById: get,
    createElement: (tag) => makeNode(tag),
    addEventListener() {},
    documentElement: { dataset: {} },
    body: makeNode("body"),
  };
  const ctx = vm.createContext({
    console, URL, URLSearchParams, Date, Math, Set, Map, JSON, Promise, Number, String, Boolean, Array, Object, RegExp, Error,
    Event: function Event(type, init) { this.type = type; this.bubbles = init?.bubbles === true; },
    document: doc,
    window: {
      location: { pathname: "/", search: "", hash: "", origin: "https://example.test", href: "https://example.test/" },
      history: { replaceState() {}, pushState() {} },
      addEventListener() {},
      matchMedia: () => ({ matches: false }),
    },
    location: { pathname: "/", search: "", hash: "", origin: "https://example.test", href: "https://example.test/" },
    history: { replaceState() {}, pushState() {} },
    navigator: { clipboard: { writeText: async () => {} } },
    localStorage: globalThis.localStorage,
    sessionStorage: globalThis.sessionStorage,
    setTimeout: () => 0,
    clearTimeout: () => {},
    setInterval: () => 0,
    clearInterval: () => {},
    requestAnimationFrame: (fn) => fn(),
    fetch: fakeFetch,
    api,
    runView,
    result: { createTitleToggleTracker: () => ({ bind: () => ({ refresh() {}, reset() {} }) }) },
    i18n,
    t: i18n.t,
    modelKind: () => null,
    markTopicLanguage: () => {},
    createLimitTracker, fieldMaxLength, ...formLink,
    createPaidReceipts: () => ({ state: () => ({ uncertain: false }), clear: () => true, subscribe() {} }),
    sidebar: { forgetPrefetch() {}, render() {}, update() {}, setActive() {}, load() {} },
    compareView: { wire() {} },
    resultView: { wire() {} },
    byokFields: { wire() {} },
  });
  vm.runInContext(appSource, ctx);
  const respond = (idx, body, status = 200) => {
    const req = pending[idx];
    req.resolve({
      ok: status >= 200 && status < 300,
      status,
      headers: { get: (k) => (String(k).toLowerCase() === "content-type" ? "application/json" : null) },
      json: async () => body,
      text: async () => JSON.stringify(body),
    });
  };
  const turn = () => new Promise((r) => setImmediate(r));
  return { ctx, get, pending, respond, turn, focused: () => focused, clearFocus: () => { focused = null; } };
}

const savedSummary = {
  saved: true,
  llm_provider: "qwen",
  llm_model: "deepseek-v4.1-flash",
  llm_key_hint: "1234",
  search: "tavily",
  search_key_hint: "5678",
  saved_at: "2026-12-09T00:00:00Z",
};

const out = {};
for (const lang of ["English", "Simplified Chinese"]) {
  const f = makeFixture(lang);
  vm.runInContext(`
    accountMode = true;
    accountEmail = "user@example.org";
    accountKeysSaved = true;
    authConfig = { enabled: true };
  `, f.ctx);

  // 1. Opened from a failed run's "Change the model" after provider_output_limit (saved keys)
  f.clearFocus();
  const fromRun = vm.runInContext('openKeyForm({ kind: "provider_output_limit", model: "deepseek-v4.1-flash" })', f.ctx);
  await f.turn();
  const savedReqIdx = f.pending.findIndex((r) => r.url.includes("/api/auth/keys"));
  f.respond(savedReqIdx, savedSummary);
  await f.turn();
  const runCase = {
    reasonHidden: f.get("#byok-reason").hidden,
    reasonText: f.get("#byok-reason").textContent,
    accountNote: f.get("#byok-account-note").textContent,
    focused: f.focused(),
  };
  f.get("#byok-skip").onclick();
  await fromRun;

  // 2. Opened from the account menu (DOM click event passed to openKeyForm)
  f.clearFocus();
  const fromMenu = vm.runInContext('openKeyForm({ type: "click" })', f.ctx);
  await f.turn();
  const menuReqIdx = f.pending.length - 1;
  f.respond(menuReqIdx, savedSummary);
  await f.turn();
  const menuCase = {
    reasonHidden: f.get("#byok-reason").hidden,
    reasonText: f.get("#byok-reason").textContent,
    accountNote: f.get("#byok-account-note").textContent,
    focused: f.focused(),
  };
  f.get("#byok-skip").onclick();
  await fromMenu;

  // 3. Account with NO saved keys: note still tells them to add keys; reason focuses #byok-model.
  vm.runInContext("accountKeysSaved = false;", f.ctx);
  f.clearFocus();
  const noSaved = vm.runInContext('openKeyForm({ kind: "provider_output_limit", model: "deepseek-v4.1-flash" })', f.ctx);
  await f.turn();
  const noSavedCase = {
    accountNote: f.get("#byok-account-note").textContent,
    focused: f.focused(),
  };
  f.get("#byok-skip").onclick();
  await noSaved;

  out[lang] = { runCase, menuCase, noSavedCase };
}
process.stdout.write(JSON.stringify(out));
"""


def test_key_form_opened_from_output_limit_names_reason_focuses_model_and_recognizes_saved_keys():
    """Issue #912: from a failed run's Change the model, openKeyForm() shows why
    and focuses the model field; from the account menu it does neither; an
    account with saved keys is told they are saved rather than asked to add them."""
    node = shutil.which("node")
    assert node, "Node must execute the actual client; skipping loses the seam"
    done = subprocess.run(
        [node, "--input-type=module", "-e", _KEY_FORM_HARNESS],
        capture_output=True, text=True, encoding="utf-8", timeout=30,
        input=json.dumps({"root": ROOT.as_posix()}), check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    out = json.loads(done.stdout)

    en = out["English"]
    assert en["runCase"]["reasonHidden"] is False
    assert "deepseek-v4.1-flash" in en["runCase"]["reasonText"]
    assert "output limit" in en["runCase"]["reasonText"]
    assert en["runCase"]["focused"] == "byok-saved-model"
    assert "Add the keys your runs will use" not in en["runCase"]["accountNote"]
    assert "saved with your account" in en["runCase"]["accountNote"]

    assert en["menuCase"]["reasonHidden"] is True
    assert en["menuCase"]["reasonText"] == ""
    assert en["menuCase"]["focused"] == "byok-title"
    assert "Add the keys your runs will use" not in en["menuCase"]["accountNote"]

    assert "Add the keys your runs will use" in en["noSavedCase"]["accountNote"]
    assert en["noSavedCase"]["focused"] == "byok-model"

    zh = out["Simplified Chinese"]
    assert zh["runCase"]["reasonHidden"] is False
    assert "deepseek-v4.1-flash" in zh["runCase"]["reasonText"]
    assert "输出上限" in zh["runCase"]["reasonText"]
    assert zh["runCase"]["focused"] == "byok-saved-model"
    assert "请添加运行时使用的 API Key" not in zh["runCase"]["accountNote"]
    assert "已加密保存到你的账号里" in zh["runCase"]["accountNote"]

    assert zh["menuCase"]["reasonHidden"] is True
    assert zh["menuCase"]["focused"] == "byok-title"
    assert "请添加运行时使用的 API Key" in zh["noSavedCase"]["accountNote"]
    assert zh["noSavedCase"]["focused"] == "byok-model"
