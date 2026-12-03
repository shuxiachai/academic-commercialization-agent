/* Runs the claim-confirm workflow's inline script against an in-memory GitHub.
 *
 * actions/github-script v9 builds an AsyncFunction whose parameters are the
 * names it injects (src/async-function.ts) and calls it with the script's
 * text as the body; this does the same. The script needs only github, context
 * and core, so every other injected name throws when touched: a script that
 * reached for require() or a second token would fail here, not in production.
 *
 * Input on stdin: {"script": "...", "scenario": {...}} as written by
 * tests/test_claim_confirm_workflow.py. Output on stdout: what was posted, the
 * run summary and the log, as JSON.
 */
import fs from 'node:fs';

const {script, scenario} = JSON.parse(fs.readFileSync(0, 'utf8'));
const {repo, issues, pulls, issueNumber, comment} = scenario;

// The REST listings return pull requests as issues; so does this one.
const pullAsIssue = pull => ({...pull, pull_request: {url: `pulls/${pull.number}`}});
const everything = () => [...issues, ...pulls.map(pullAsIssue)];
const shape = item => ({
  number: item.number, state: item.state, user: item.user, assignees: item.assignees, labels: item.labels ?? [],
  comments: item.comments.length, ...(item.pull_request ? {pull_request: item.pull_request} : {}),
});
function find(number) {
  const item = everything().find(candidate => candidate.number === number);
  if (!item) throw Object.assign(new Error(`Not Found: #${number}`), {status: 404});
  return item;
}
function sameRepo(params) {
  if (params.owner !== repo.owner || params.repo !== repo.repo) throw new Error(`Wrong repository: ${params.owner}/${params.repo}`);
}

const posted = [];
const github = {
  rest: {
    issues: {
      get: async params => { sameRepo(params); return {data: shape(find(params.issue_number))}; },
      listComments: async params => { sameRepo(params); return {data: find(params.issue_number).comments}; },
      listForRepo: async params => {
        sameRepo(params);
        const state = params.state ?? 'open';  // the API's default
        const listed = everything().filter(item =>
          (state === 'all' || item.state === state)
          && (params.creator === undefined || item.user.login === params.creator)
          && (params.assignee === undefined || item.assignees.some(a => a.login === params.assignee)));
        return {data: listed.map(shape)};
      },
      createComment: async params => {
        sameRepo(params);
        posted.push({issue_number: params.issue_number, body: params.body});
        return {data: {}};
      },
    },
    pulls: {
      list: async params => {
        sameRepo(params);
        const state = params.state ?? 'open';
        return {data: pulls.filter(pull => state === 'all' || pull.state === state)};
      },
    },
  },
  // One page is the whole listing here.
  paginate: async (method, params) => (await method(params)).data,
};

const summary = [];
const log = [];
const core = {
  info: message => log.push(String(message)),
  summary: {addRaw(text) { summary.push(String(text)); return this; }, async write() { return this; }},
};
const context = {repo, payload: {issue: shape(find(issueNumber)), comment}};

const forbidden = name => new Proxy(function () {}, {
  get() { throw new Error(`The script used ${name}`); },
  apply() { throw new Error(`The script used ${name}`); },
});
const injected = {
  require: forbidden('require'), __original_require__: forbidden('__original_require__'),
  github, octokit: github, getOctokit: forbidden('getOctokit'), context, core,
  exec: forbidden('exec'), glob: forbidden('glob'), io: forbidden('io'),
};
const AsyncFunction = Object.getPrototypeOf(async () => null).constructor;
await new AsyncFunction(...Object.keys(injected), script)(...Object.values(injected));

process.stdout.write(JSON.stringify({posted, summary: summary.join(''), log}));
