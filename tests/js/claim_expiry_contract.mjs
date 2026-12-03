/* Runs one of the claim-expiry workflow's inline scripts against an in-memory GitHub.
 *
 * As tests/js/claim_confirm_contract.mjs does, this builds the AsyncFunction
 * actions/github-script v9 builds (src/async-function.ts) over the names it
 * injects, and calls it with the script's text as the body. The scripts need
 * github, context, core, and require('fs') for the backup file between steps;
 * every other injected name throws when touched, and require gives out only
 * an in-memory fs with the two calls the scripts make.
 *
 * Input on stdin: {"script": "...", "scenario": {...}} as written by
 * tests/test_claim_expiry_workflow.py. Output on stdout, as JSON: every
 * write call in order, the summary, outputs, the files written, the error if
 * the script threw, and the issues and pull requests as they ended.
 */
import fs from 'node:fs';

const {script, scenario} = JSON.parse(fs.readFileSync(0, 'utf8'));
const {repo, now, env = {}, eventName = 'schedule', payload = {}} = scenario;
const issues = scenario.issues ?? [];
const pulls = scenario.pulls ?? [];
const files = {...(scenario.files ?? {})};

Date.now = () => Date.parse(now);
process.env.CLAIM_EXPIRY_MODE = env.CLAIM_EXPIRY_MODE ?? '';
process.env.BACKUP_FILE = env.BACKUP_FILE ?? '';

const fail = (status, message) => { throw Object.assign(new Error(message), {status}); };
const everything = () => [...issues, ...pulls];
const isPull = item => pulls.includes(item);
const labels = item => (item.labels ?? []).map(name => ({name}));
// What the REST issue endpoints return, for an issue or a pull request.
const asIssue = item => ({
  number: item.number, title: item.title ?? '', body: item.body ?? '', state: item.state ?? 'open',
  user: item.user, labels: labels(item), assignees: (item.assignees ?? []).map(login => ({login})),
  comments: (item.comments ?? []).length, closed_at: item.closed_at ?? null,
  ...(isPull(item) ? {pull_request: {url: `pulls/${item.number}`, merged_at: item.merged_at ?? null}} : {}),
});
const asPull = item => ({
  number: item.number, title: item.title ?? '', body: item.body ?? '', state: item.state ?? 'open',
  user: item.user, labels: labels(item), head: {sha: item.head}, assignees: (item.assignees ?? []).map(login => ({login})),
});
function find(number, from = everything()) {
  return from.find(item => item.number === number) ?? fail(404, `Not Found: #${number}`);
}
function sameRepo(params) {
  if (params.owner !== repo.owner || params.repo !== repo.repo) throw new Error(`Wrong repository: ${params.owner}/${params.repo}`);
}
const thread = item => (item.comments ??= []).map(comment => ({
  ...comment, updated_at: comment.updated_at ?? comment.created_at,
  html_url: `https://github.com/${repo.owner}/${repo.repo}/issues/${item.number}#issuecomment-${comment.id}`,
}));

const calls = [];
const record = (method, params) => {
  const {owner, repo: name, ...rest} = params;
  calls.push({method, ...rest});
};
const read = handler => async params => { sameRepo(params); return {data: handler(params)}; };
const write = (method, handler) => async params => { sameRepo(params); record(method, params); return {data: handler(params) ?? {}}; };

const github = {
  rest: {
    issues: {
      get: read(params => asIssue(find(params.issue_number))),
      listForRepo: read(params => {
        const state = params.state ?? 'open';
        return everything().filter(item =>
          (state === 'all' || (item.state ?? 'open') === state)
          && (params.creator === undefined || item.user.login === params.creator)
          && (params.labels === undefined || params.labels.split(',').every(name => (item.labels ?? []).includes(name)))
        ).map(asIssue);
      }),
      listComments: read(params => thread(find(params.issue_number))),
      listEventsForTimeline: read(params => find(params.issue_number).timeline ?? []),
      createComment: write('issues.createComment', params => {
        const item = find(params.issue_number);
        (item.comments ??= []).push({id: 9000 + calls.length, user: {login: 'github-actions[bot]', type: 'Bot'},
          created_at: now, body: params.body});
      }),
      deleteComment: write('issues.deleteComment', params => {
        const owner = everything().find(item => (item.comments ?? []).some(comment => comment.id === params.comment_id));
        if (!owner) fail(404, `Not Found: comment ${params.comment_id}`);
        owner.comments = owner.comments.filter(comment => comment.id !== params.comment_id);
      }),
      removeAssignees: write('issues.removeAssignees', params => {
        const item = find(params.issue_number);
        item.assignees = (item.assignees ?? []).filter(login => !params.assignees.includes(login));
      }),
      removeLabel: write('issues.removeLabel', params => {
        const item = find(params.issue_number);
        if (!(item.labels ?? []).includes(params.name)) fail(404, 'Label does not exist');
        item.labels = item.labels.filter(name => name !== params.name);
      }),
    },
    pulls: {
      get:read(params => asPull(find(params.pull_number, pulls))),
      listReviews: read(params => find(params.pull_number, pulls).reviews ?? []),
      listReviewComments: read(params => find(params.pull_number, pulls).review_comments ?? []),
      listCommits: read(params => find(params.pull_number, pulls).commits ?? []),
      update: write('pulls.update', params => { find(params.pull_number, pulls).state = params.state; }),
    },
  },
  // One page is the whole listing here.
  paginate: async (method, params) => (await method(params)).data,
};

const summary = [];
const log = [];
const outputs = {};
let failed = null;
const core = {
  info: message => log.push(String(message)),
  setOutput: (name, value) => { outputs[name] = String(value); },
  setFailed: message => { failed = String(message); },
  summary: {addRaw(text) { summary.push(String(text)); return this; }, async write() { return this; }},
};
const context = {repo, eventName, payload};

const memoryFs = {
  writeFileSync: (path, data) => { files[path] = String(data); },
  readFileSync: path => {
    if (!(path in files)) throw Object.assign(new Error(`ENOENT: no such file, open '${path}'`), {code: 'ENOENT'});
    return files[path];
  },
};
const forbidden = name => new Proxy(function () {}, {
  get() { throw new Error(`The script used ${name}`); },
  apply() { throw new Error(`The script used ${name}`); },
});
const require = name => {
  if (name === 'fs') return memoryFs;
  throw new Error(`The script required ${name}`);
};
const injected = {
  require, __original_require__: forbidden('__original_require__'),
  github, octokit: github, getOctokit: forbidden('getOctokit'), context, core,
  exec: forbidden('exec'), glob: forbidden('glob'), io: forbidden('io'),
};
const AsyncFunction = Object.getPrototypeOf(async () => null).constructor;
let error = null;
try {
  await new AsyncFunction(...Object.keys(injected), script)(...Object.values(injected));
} catch (thrown) {
  // github-script reports a thrown error as the step's failure.
  error = String(thrown?.message ?? thrown);
}

process.stdout.write(JSON.stringify({calls, summary: summary.join(''), log, outputs, files, failed, error, issues, pulls}));
