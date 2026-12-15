// Pure table logic: columns, effective values, filter, sort, group, views, the URL form of a view state, and the sync status.
//
// This module does not touch the DOM, so `dev/test.mjs` can test it in Node. Functions that need
// the user login, the time or permissions take a context `ctx = {me, now, today, permissions}`:
// `now` is in milliseconds, `today` is the local date as `YYYY-MM-DD`, and `permissions` maps a
// repo slug to `{login: level}`.

const DAY_MS = 86400000;

/** Display labels for discrete values, by vocabulary. The application sets `waiting.me` to the login of the user. */
export const LABELS = {
  waiting: {
    me: 'me', maintainer: 'maintainer', author: 'author', external: 'external',
    nobody: 'nobody', none: 'none',
  },
  flags: {
    trivial: 'Trivial', serious: 'Serious', injection: 'Injection?', superseded: 'Superseded', duplicate: 'Duplicate',
    findings: 'Findings',
  },
  wait: { '30+': '30d or more', '14-29': '14 to 29d', '7-13': '7 to 13d', '0-6': 'under 7d', none: 'no wait' },
  stale: { new: 'new', code: 'code changed', conversation: 'new activity', fresh: 'fresh' },
  ci: { red: 'red', pending: 'pending', green: 'green', none: 'none' },
  merge: { code: 'code conflict', conflict: 'conflict', trivial: 'trivial conflict', unknown: 'unknown', mergeable: 'mergeable' },
  decision: {
    APPROVED: 'approved', CHANGES_REQUESTED: 'changes requested', REVIEW_REQUIRED: 'review required',
  },
  agent: { none: 'none', assisted: 'assisted', authored: 'authored', unknown: 'not stated' },
  state: { open: 'open', draft: 'draft', merged: 'merged', closed: 'closed' },
  pin: { pinned: 'pinned' },
  queue: { ready: 'Ready', queued: 'Queued' },
  authorType: {
    bot: 'bot', first_timer: 'first on GitHub', first_pr: 'first PR here', contributor: 'contributor',
    triage: 'triage', write: 'write',
  },
  assigned: { nobody: 'nobody', no_write: 'no write access', write: 'write', assigned: 'assigned' },
  waitRule: { opened: 'opened', ready: 'marked ready', author_acted: 'author acted', contact: 'reviewer contacted author' },
};

/**
 * Short forms of discrete values, for a narrow column. A vocabulary absent here has no short form.
 * The forms are one letter, except the symbols and abbreviations of `waiting`, `ci` and `merge`.
 */
export const SHORT = {
  authorType: { bot: 'B', first_timer: 'N', first_pr: '1', contributor: 'C', triage: 'T', write: 'W' },
  stale: { new: 'N', code: 'C', conversation: 'A' },
  state: { open: 'O', draft: 'D', merged: 'M', closed: 'X' },
  waiting: { maintainer: 'mnt', author: 'auth', external: 'ext', nobody: '\u2014', none: '\u2014' },
  ci: { green: '\u2713', red: '\u2715', pending: '\u2026' },
  merge: { mergeable: '\u2713', unknown: '?', code: '\u2715', conflict: '\u2715', trivial: 'C' },
};

// Effective values.

/**
 * A manual override takes priority over a direct review request and the assessment. A draft has
 * no effective waiting-on without an override; the events give its state.
 */
export function effWaiting(row, ctx) {
  if (row.user?.override_waiting_on) return row.user.override_waiting_on;
  if (rowState(row) === 'draft') return null;
  if (rowState(row) === 'open' && row.review_requests?.includes(ctx.me)) {
    return { need: 'review', kind: 'maintainer', who: [ctx.me], why: 'GitHub review requested.' };
  }
  return row.assessment?.waiting_on ?? null;
}

/** True if the user override is set and the assessment does not agree with it. */
export function waitingOverridden(row) {
  const o = row.user?.override_waiting_on;
  const a = row.assessment?.waiting_on;
  if (o == null) return false;
  if (a == null || o.kind !== a.kind) return true;
  return [...(o.who ?? [])].sort().join() !== [...(a.who ?? [])].sort().join();
}

/**
 * The waiting-on bucket: `me` if the effective waiting-on is a maintainer and names the user, else its kind.
 * With no other signal, assignment counts when the event history points to a maintainer.
 */
export function waitingKey(row, ctx) {
  const w = effWaiting(row, ctx);
  if (w) return w.kind === 'maintainer' && (w.who ?? []).includes(ctx.me) ? 'me' : w.kind;
  const mine = row.assignees?.includes(ctx.me);
  if (row.mech_waiting === 'maintainer' && mine) return 'me';
  return row.mech_waiting ?? 'none';
}

/** Select the start of the wait for the party shown in the table. */
export function waitStart(row, ctx) {
  if (rowState(row) !== 'open') return null;
  const party = effWaiting(row, ctx)?.kind ?? row.mech_waiting;
  if (row.wait_starts) return row.wait_starts[party] ?? null;
  // Rows from before the first sync only have a date for the inferred party.
  return party === row.mech_waiting && row.wait_since ? { since: row.wait_since, rule: row.wait_rule } : null;
}

export function waitDays(row, ctx) {
  const start = waitStart(row, ctx);
  if (!start) return null;
  return Math.max(0, Math.floor((ctx.now - Date.parse(start.since)) / DAY_MS));
}

function waitBucket(days) {
  if (days == null) return 'none';
  return days >= 30 ? '30+' : days >= 14 ? '14-29' : days >= 7 ? '7-13' : '0-6';
}

/** `open`, `draft`, `merged` or `closed`. */
export function rowState(row) {
  return row.state === 'open' && row.is_draft ? 'draft' : row.state;
}

/** Added plus deleted lines of one class: `source`, `test` or `generated`. */
function locLines(row, cls) {
  const x = row.loc?.[cls] ?? {};
  return (x.add ?? 0) + (x.del ?? 0);
}

/**
 * The merge state: `mergeable`, `trivial` or `code` conflict, `conflict` if the kind of conflict
 * is not known, or `unknown`.
 */
export function mergeKey(row) {
  if (row.mergeable === 'conflicting') return row.conflict_kind === 'trivial' || row.conflict_kind === 'code' ? row.conflict_kind : 'conflict';
  return row.mergeable === 'mergeable' ? 'mergeable' : 'unknown';
}

/**
 * The flags of the assessment: `trivial`, `serious`, `injection`, `superseded` or `duplicate`, and
 * `findings`, in this order.
 */
export function flagKeys(row) {
  const a = row.assessment;
  if (!a) return [];
  return [
    a.trivial?.verdict && 'trivial', a.serious_fix?.verdict && 'serious', a.injection?.verdict && 'injection',
    a.close && a.close.kind !== 'none' && a.close.kind, a.findings?.length && 'findings',
  ].filter(Boolean);
}

/** True if the PR author is no maintainer and has no triage permission: a verdict of the model is only a claim then. */
export const outsideAuthor = (row) => !permTier(row.author_permission) && !row.author_is_maintainer;

/** `write` for write, maintain and admin permission, `triage` for triage, else null. */
export function permTier(level) {
  return level === 'write' || level === 'maintain' || level === 'admin' ? 'write' : level === 'triage' ? 'triage' : null;
}

/** The permission level of a login in a repo, or null. */
export function permOf(ctx, repo, login) {
  return ctx.permissions?.[repo]?.[login] ?? null;
}

/**
 * The options of the assignee picker for the search text, as `{login, assigned, tier, other}`:
 * the assigned people, then the people of `perms` with triage permission or more (`me` first), and
 * then the text itself as a login (`other`) if no option has that login.
 */
export function assignOptions(assigned, perms, text, me) {
  const typed = text.trim().replace(/^@/, '');
  const q = typed.toLowerCase();
  const known = Object.keys(perms).filter((l) => permTier(perms[l]) && !assigned.includes(l))
    .sort((a, b) => (b === me) - (a === me) || a.localeCompare(b, undefined, { sensitivity: 'base' }));
  const all = [...assigned, ...known];
  const options = all.filter((l) => l.toLowerCase().includes(q))
    .map((login) => ({ login, assigned: assigned.includes(login), tier: permTier(perms[login]) }));
  if (q && !all.some((l) => l.toLowerCase() === q)) options.push({ login: typed, assigned: false, tier: null, other: true });
  return options;
}

/**
 * Why a bulk action does not apply to the row, or null if it applies. The actions are `close`,
 * `draft`, `ready`, `pin`, `unpin`, and `assign` and `unassign` of `logins`. The PR author can close,
 * draft and ready a PR; other people need the triage permission to close it and write to draft or ready it.
 */
export function skipReason(row, action, ctx, logins = []) {
  const has = (l) => (row.assignees ?? []).includes(l);
  if (action === 'pin') return row.user?.pinned ? 'pinned' : null;
  if (action === 'unpin') return row.user?.pinned ? null : 'not pinned';
  if (action === 'assign') return logins.every(has) ? 'assigned' : null;
  if (action === 'unassign') return logins.some(has) ? null : 'not assigned';
  if (row.state !== 'open') return row.state;
  if (action === 'draft' && row.is_draft) return 'draft';
  if (action === 'ready' && !row.is_draft) return 'ready';
  const tier = permTier(permOf(ctx, row.repo, ctx.me));
  if (row.author === ctx.me || tier === 'write' || (action === 'close' && tier === 'triage')) return null;
  return 'no permission';
}

/**
 * The rows that a bulk action changes, and a text that counts the other rows by reason, such as
 * `3 do not apply (draft: 2, merged: 1)`, or null.
 */
export function bulkPlan(rows, action, ctx, logins = []) {
  const todo = [];
  const skipped = new Map();
  for (const r of rows) {
    const why = skipReason(r, action, ctx, logins);
    if (why) skipped.set(why, (skipped.get(why) ?? 0) + 1);
    else todo.push(r);
  }
  const n = rows.length - todo.length;
  const text = n ? `${n} ${n === 1 ? 'does' : 'do'} not apply (${[...skipped].map(([why, k]) => `${why}: ${k}`).join(', ')})` : null;
  return { todo, text };
}

/**
 * The selection after a click on the checkbox of `key`. `keys` are the rows of the table in order.
 * The click toggles the row; with `shift`, all rows from `anchor` to `key` take the new state of `key`.
 */
export function clickSelect(selected, keys, key, anchor, shift) {
  const on = !selected.has(key);
  const a = shift ? keys.indexOf(anchor) : -1;
  const b = keys.indexOf(key);
  const out = new Set(selected);
  for (const k of a < 0 ? [key] : keys.slice(Math.min(a, b), Math.max(a, b) + 1)) {
    if (on) out.add(k);
    else out.delete(k);
  }
  return out;
}

/** The selection after a click on the header checkbox: all `keys`, or none if all are selected. */
export function selectAll(selected, keys) {
  return keys.length && keys.every((k) => selected.has(k)) ? new Set() : new Set(keys);
}

/** The author on one scale, lowest first: `bot`, `first_timer`, `first_pr`, `contributor`, `triage`, `write`. */
export function authorType(row) {
  if (row.author_is_bot) return 'bot';
  const assoc = row.author_association;
  if (assoc === 'first_timer') return 'first_timer';
  if (assoc === 'first_time_contributor') return 'first_pr';
  if (row.author_permission) return permTier(row.author_permission) ?? 'contributor';
  if (assoc === 'member' || assoc === 'owner') return 'write';
  return assoc === 'collaborator' ? 'triage' : 'contributor';
}

/**
 * `nobody`, `no_write` (no assignee has write permission) or `write`.
 * With no permission data for the repo, `nobody` or `assigned`.
 */
export function assignedKey(row, ctx) {
  const who = row.assignees ?? [];
  if (!who.length) return 'nobody';
  const perms = ctx.permissions?.[row.repo];
  if (!perms || !Object.keys(perms).length) return 'assigned';
  return who.some((l) => permTier(perms[l]) === 'write') ? 'write' : 'no_write';
}

/**
 * True if the PR is snoozed today. `today` is a local `YYYY-MM-DD` date. With a date set, the date
 * decides (the backend ends the snooze at the date); else "until change" snoozes.
 */
export function isSnoozed(row, today) {
  const u = row.user ?? {};
  return u.snoozed_until ? u.snoozed_until.slice(0, 10) >= today : !!u.snooze_until_change;
}

/** The last hidden day. Snoozes include the selected date in local time. */
export function snoozeThrough(now, days) {
  const d = new Date(now);
  d.setDate(d.getDate() + (days === 'monday' ? (7 - d.getDay()) % 7 : days - 1));
  return localDate(d);
}

/** The local date of `now` as `YYYY-MM-DD`. */
export function localDate(now) {
  const d = new Date(now);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

export function rowKey(row) {
  return `${row.repo}#${row.number}`;
}

// Sync status, from `/api/meta`.

/** The done part of `{done, total}`, from 0 to 1, or null if the total is not known. */
function fraction(p) {
  return p?.total ? Math.min(1, p.done / p.total) : null;
}

/**
 * The state of the sync button: `busy` while a sync runs, the `label`, `fill` (the done part of the
 * current step of the GitHub reads, or null if not known), and `line` (the done part of the git
 * steps or of the panel fill, or null if neither runs). The table has the new facts during both.
 */
export function syncButton(meta) {
  const busy = (meta?.repos ?? []).some((r) => r.syncing);
  if (busy && meta.sync?.phase !== 'git') return { busy, label: meta.sync?.step ?? 'Syncing', fill: fraction(meta.sync), line: null };
  const p = busy ? meta.sync : meta?.warm;
  return { busy, label: 'Sync', fill: null, line: p ? (fraction(p) ?? 0) : null };
}

/** True for an open PR that the triage pass assesses: not a draft, not queued, and stale. */
export const assessCandidate = (row) => row.state === 'open' && !row.is_draft && !row.merge_queue && row.stale !== 'fresh';

/**
 * The state of the Assess button and of the text after it: `{label, running, fill, result, title}`.
 * `count` is the count of candidates. `result` counts the failed and skipped PRs of the last run,
 * and `title` lists them.
 */
export function assessButton(meta, count) {
  const run = meta?.assess;
  if (run) {
    return { label: `Assessing ${run.done}/${run.total ?? '?'}`, running: true, fill: fraction(run), result: '', title: '' };
  }
  const last = meta?.last_assess;
  const failed = last?.error ? [last.error] : (last?.failed ?? []).map((f) => `#${f.number}: ${f.reason}`);
  const skipped = (last?.skipped ?? []).map((f) => `#${f.number}: changed since sync`);
  const result = [failed.length && (last.error ? 'assessment failed' : `${failed.length} failed`),
    skipped.length && `${skipped.length} skipped`, last?.stopped && `stopped: ${last.stopped}`].filter(Boolean).join(', ');
  return { label: `Assess ${count}`, running: false, fill: null, result, title: [...failed, ...skipped].join('\n') };
}

/** The seconds left in the run `run` of `meta.assess`: the time for each finished PR times the PRs left; or null. */
export function assessEta(run, now) {
  if (!run?.done || run.total == null) return null;
  return (now - Date.parse(run.started_at)) / 1000 / run.done * (run.total - run.done);
}

/** The order of the states of the PRs of a run in the Assess card. */
const ITEM_ORDER = { running: 0, failed: 1, skipped: 2, queued: 3, done: 4 };

/** The items of a run, running PRs first, then failed, skipped, queued and done. */
export const assessItems = (run) => [...(run?.items ?? [])].sort((a, b) => ITEM_ORDER[a.state] - ITEM_ORDER[b.state]);

/** The state of each queued or running PR of a run, by row key. */
export const assessMarks = (run) =>
  new Map((run?.items ?? []).filter((i) => i.state === 'queued' || i.state === 'running').map((i) => [rowKey(i), i.state]));

/** A count of tokens such as `950`, `12.3k` or `4.1M`. */
const tokens = (n) => (n < 1000 ? `${n}` : n < 1e6 ? `${(n / 1000).toFixed(1)}k` : `${(n / 1e6).toFixed(1)}M`);

/** The token usage of a run as `12.3k in, 4.1k out, 80.0k cache read, 2.0k cache write`. */
export function tokenText(usage) {
  const parts = [['input_tokens', 'in'], ['output_tokens', 'out'], ['cache_read_input_tokens', 'cache read'], ['cache_creation_input_tokens', 'cache write']];
  return parts.filter(([k]) => usage?.[k]).map(([k, label]) => `${tokens(usage[k])} ${label}`).join(', ') || 'none';
}

/** A cost that claude reports, such as `~$0.42`. With a subscription it is an estimate. */
export const costText = (usd) => `~$${usd.toFixed(2)}`;

/** A duration such as `42s`, `23m` or `2h 5m`, in the style of the ages. */
export function duration(seconds) {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s}s`;
  const min = Math.round(s / 60);
  return min < 60 ? `${min}m` : `${Math.floor(min / 60)}h${min % 60 ? ` ${min % 60}m` : ''}`;
}

/** A rate limit as `remaining / limit, resets in 23m`. `reset` is in epoch seconds, `now` in milliseconds. */
export function limitText(l, now) {
  const left = l.reset - now / 1000;
  return `${l.remaining} / ${l.limit}, ${left > 0 ? `resets in ${duration(left)}` : 'resets now'}`;
}

/** A count and a noun, such as `1 comment` or `3 comments`. */
export const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;

// Columns.
//
// A column has an `id` and a header `label`. A column with `key` is discrete: `key(row, ctx)` gives
// a string or an array of strings, used to filter and group. `vocab` names its `LABELS` entry, and
// `order` gives the rank of its values; ranked values sort by rank. `sort(row, ctx)` gives the sort
// value when it is not the rank. `firstDir` is the direction of the first click (1 ascending, -1 descending).
// `llm` marks columns that come from the assessment. `width` is the default width in pixels, and
// `head` replaces `label` in the header. `people` marks columns of people. A column narrower than
// `compactBelow` pixels shows its compact form (for people, only the pictures). `minWidth` is the
// least width in pixels. `help` defines the column in the header tooltip. The order of `COLUMNS` is
// the default layout order.

const enumOrder = (vocab) => Object.keys(LABELS[vocab]);

export const COLUMNS = [
  { id: 'pin', label: 'Pin', head: '', key: (r) => (r.user?.pinned ? 'pinned' : ''), vocab: 'pin', order: ['pinned'], width: 24 },
  { id: 'number', label: '#', minWidth: 62, sort: (r) => r.number, firstDir: -1, width: 64 },
  { id: 'title', label: 'Title', sort: (r) => r.title.toLowerCase(), width: 480 },
  { id: 'author', label: 'Author', people: true, compactBelow: 90, key: (r) => r.author, width: 140 },
  { id: 'authorType', label: 'Author type', help: 'The author: bot, new on GitHub, first PR here, contributor, or triage or write access.', compactBelow: 113, key: authorType, vocab: 'authorType', order: enumOrder('authorType'), width: 116 },
  { id: 'loc', label: 'LOC', help: 'Lines added and deleted in source files.', sort: (r) => locLines(r, 'source'), width: 100 },
  { id: 'tloc', label: 'Test LOC', help: 'Lines added and deleted in test files.', sort: (r) => locLines(r, 'test'), width: 92 },
  { id: 'gloc', label: 'Gen LOC', help: 'Lines added and deleted in generated files, such as snapshots.', sort: (r) => locLines(r, 'generated'), width: 92 },
  { id: 'waiting', label: 'Waiting on', help: 'Who must act next, and on what. Hover to see why.', people: true, compactBelow: 90, key: waitingKey, vocab: 'waiting', order: ['me', 'maintainer', 'external', 'author', 'nobody', 'none'], llm: true, width: 150 },
  { id: 'wait', label: 'Wait', help: 'Estimated days the current party has owed an action. Hover to see the event.', key: (r, c) => waitBucket(waitDays(r, c)), vocab: 'wait', order: enumOrder('wait'), sort: waitDays, firstDir: -1, width: 62 },
  { id: 'flags', label: 'Flags', help: 'Trivial: a reviewer can confirm the change at a glance. Serious: it fixes a problem of a listed kind. Injection?: a PR text holds instructions for an AI. Superseded or Duplicate: the author or a maintainer says so. Findings: problems that block the merge. Dim Trivial and Serious: a claim of the model on a PR by an outside author.', key: flagKeys, vocab: 'flags', order: enumOrder('flags'), sort: (r) => rank(COL.flags, flagKeys(r)[0]), llm: true, width: 150 },
  { id: 'assignees', label: 'Assignees', help: 'The people assigned on GitHub.', people: true, compactBelow: 90, key: (r) => r.assignees ?? [], width: 110 },
  { id: 'assigned', label: 'Assigned', help: 'If an assignee has write access.', key: assignedKey, vocab: 'assigned', order: enumOrder('assigned'), width: 116 },
  { id: 'area', label: 'Areas', key: (r) => r.areas ?? [], sort: (r) => r.areas?.[0]?.toLowerCase() ?? null, width: 110 },
  { id: 'ci', label: 'CI', help: 'The state of the CI checks on the head commit.', compactBelow: 80, key: (r) => r.ci?.state ?? '', vocab: 'ci', order: enumOrder('ci'), width: 44 },
  { id: 'mergeable', label: 'Merge', help: 'If the PR merges into its base with no conflict.', compactBelow: 90, key: mergeKey, vocab: 'merge', order: enumOrder('merge'), width: 58 },
  { id: 'approvals', label: 'Approvals', help: 'Approvals (dim if they do not count), then requests for changes (red ring).', people: true, compactBelow: 90, key: (r) => r.review_decision ?? '', vocab: 'decision', sort: (r) => (r.approvals ?? []).filter((a) => a.counts).length, firstDir: -1, width: 96 },
  { id: 'queue', label: 'Queue', help: 'Ready when GitHub reports approval, green CI and no conflicts, and you approved the current commit.', key: queueKey, vocab: 'queue', order: enumOrder('queue'), width: 85 },
  { id: 'agent', label: 'Agent', help: 'What the PR says about the use of an AI agent.', key: (r) => r.agent_disclosure ?? '', vocab: 'agent', order: enumOrder('agent'), width: 88 },
  { id: 'stale', label: 'Stale', help: 'What changed on the PR after its assessment.', compactBelow: 110, key: (r) => r.stale ?? '', vocab: 'stale', order: enumOrder('stale'), width: 112 },
  { id: 'opened', label: 'Opened', sort: (r) => r.created_at, width: 70 },
  { id: 'updated', label: 'Updated', sort: (r) => r.updated_at, firstDir: -1, width: 74 },
  { id: 'state', label: 'State', compactBelow: 74, key: rowState, vocab: 'state', order: enumOrder('state'), width: 76 },
  { id: 'labels', label: 'Labels', key: (r) => r.labels ?? [], width: 170 },
  { id: 'repo', label: 'Repo', key: (r) => r.repo, width: 130 },
  { id: 'closed', label: 'Closed', sort: (r) => r.closed_at, firstDir: -1, width: 70 },
];

export const COL = Object.fromEntries(COLUMNS.map((c) => [c.id, c]));

export const DEFAULT_COLS = [
  'pin', 'number', 'title', 'author', 'loc', 'tloc', 'waiting', 'wait', 'flags', 'assignees', 'area', 'ci', 'mergeable',
];

/** The label of a discrete value of a column. */
export function valueLabel(col, value) {
  if (value === '') return '(none)';
  return (col.vocab && LABELS[col.vocab]?.[value]) ?? value;
}

/** The values of a discrete column for a row, as a non-empty array of strings. */
function keysOf(col, row, ctx) {
  const v = col.key(row, ctx);
  if (Array.isArray(v)) return v.length ? v.map(String) : [''];
  return [v == null ? '' : String(v)];
}

/** The rank of a value: its index in `order`, after all others if absent, null if empty. */
function rank(col, value) {
  if (value === '' || value == null) return null;
  const i = col.order?.indexOf(value) ?? -1;
  return i < 0 ? (col.order?.length ?? 0) : i;
}

function sortValue(col, row, ctx) {
  if (col.sort) return col.sort(row, ctx);
  const v = col.key(row, ctx);
  if (col.order) return rank(col, v);
  return Array.isArray(v) ? v.join(', ').toLowerCase() || null : v?.toLowerCase?.() ?? v;
}

// View state.

/** Show toggles. `true` shows the PRs of that kind. `mine` is the PRs of the user. */
export const TOGGLES = { drafts: 'Drafts', bots: 'Bots', mine: 'My PRs', queue: 'Merge queue', snoozed: 'Snoozed', closed: 'Closed' };
const DEFAULT_TOGGLES = { drafts: true, bots: true, mine: true, queue: false, snoozed: false, closed: false };
const DEFAULT_SORT = [{ col: 'wait', dir: -1 }];

/**
 * Returns a complete, canonical view state from a partial one.
 * Unknown columns are dropped and filter values are sorted. `cols` is the set of shown columns, in
 * `COLUMNS` order; the display order comes from the layout.
 */
export function makeState(p = {}) {
  const filters = {};
  for (const [c, vals] of Object.entries(p.filters ?? {})) {
    if (!COL[c]?.key || !Array.isArray(vals) || !vals.length) continue;
    filters[c] = [...new Set(vals.map(String))].sort();
  }
  return {
    sort: (Array.isArray(p.sort) ? p.sort : DEFAULT_SORT).filter((k) => COL[k?.col]).map((k) => ({ col: k.col, dir: k.dir < 0 ? -1 : 1 })),
    group: COL[p.group]?.key ? p.group : null,
    filters,
    search: typeof p.search === 'string' ? p.search : '',
    cols: COLUMNS.map((c) => c.id).filter((c) => (Array.isArray(p.cols) ? p.cols : DEFAULT_COLS).includes(c)),
    toggles: Object.fromEntries(Object.keys(TOGGLES).map((t) => [t, !!(p.toggles?.[t] ?? DEFAULT_TOGGLES[t])])),
  };
}

/**
 * Returns a complete layout from a partial one: `order` lists every column once, and `widths` maps
 * column ids to widths in pixels. Columns absent from `order` take their place after their
 * predecessor in `COLUMNS`.
 */
export function makeLayout(p) {
  const order = [...new Set(Array.isArray(p?.order) ? p.order : [])].filter((c) => COL[c]);
  COLUMNS.forEach((c, i) => {
    if (!order.includes(c.id)) order.splice(i === 0 ? 0 : order.indexOf(COLUMNS[i - 1].id) + 1, 0, c.id);
  });
  const widths = {};
  for (const [c, w] of Object.entries(p?.widths ?? {})) if (COL[c] && Number.isFinite(w) && w > 0) widths[c] = Math.round(w);
  return { order, widths };
}

/**
 * Moves column `dragged` to the gap on `side` (`left` or `right`) of column `target`, as seen among
 * the `visible` columns. A gap next to the dragged column leaves the order as it is.
 */
export function moveColumn(order, visible, dragged, target, side) {
  const vis = order.filter((c) => visible.includes(c));
  const gap = vis.indexOf(target) + (side === 'right' ? 1 : 0);
  const from = vis.indexOf(dragged);
  if (from < 0 || gap === from || gap === from + 1) return order;
  const out = order.filter((c) => c !== dragged);
  out.splice(out.indexOf(target) + (side === 'right' ? 1 : 0), 0, dragged);
  return out;
}

/** Columns whose content can be long; fitting them to the content stops at `FIT_CAP` pixels. */
const FIT_CAPPED = new Set(['title', 'labels']);
const FIT_CAP = 600;

/** The width that shows the widest content (in pixels, padding included) of a column without cutting. */
export function fitWidth(colId, contentWidths) {
  const w = Math.ceil(Math.max(0, ...contentWidths));
  return FIT_CAPPED.has(colId) ? Math.min(FIT_CAP, w) : w;
}

const sortParam = (sort) => sort.map((k) => (k.dir < 0 ? '-' : '') + k.col).join(',');

/** Encodes a state as a query string. Parts equal to the default are left out, so the default state is ''. */
export function encodeState(state) {
  const s = makeState(state);
  const p = new URLSearchParams();
  if (s.search) p.set('q', s.search);
  if (sortParam(s.sort) !== sortParam(DEFAULT_SORT)) p.set('sort', sortParam(s.sort));
  if (s.group) p.set('group', s.group);
  for (const c of Object.keys(s.filters).sort()) for (const v of s.filters[c]) p.append(`f.${c}`, v);
  const shown = Object.keys(TOGGLES).filter((t) => s.toggles[t]).join(',');
  if (shown !== Object.keys(TOGGLES).filter((t) => DEFAULT_TOGGLES[t]).join(',')) p.set('show', shown);
  if (s.cols.join() !== DEFAULT_COLS.join()) p.set('cols', s.cols.join(','));
  return p.toString();
}

/** Decodes a query string made by `encodeState`. Unknown parts are ignored. */
export function decodeState(query) {
  const p = new URLSearchParams(query);
  const s = { filters: {} };
  if (p.has('q')) s.search = p.get('q');
  if (p.has('sort')) {
    s.sort = p.get('sort').split(',').filter(Boolean)
      .map((t) => (t.startsWith('-') ? { col: t.slice(1), dir: -1 } : { col: t, dir: 1 }));
  }
  if (p.has('group')) s.group = p.get('group');
  for (const [k, v] of p) if (k.startsWith('f.')) (s.filters[k.slice(2)] ??= []).push(v);
  if (p.has('show')) {
    const shown = new Set(p.get('show').split(','));
    s.toggles = Object.fromEntries(Object.keys(TOGGLES).map((t) => [t, shown.has(t)]));
  }
  if (p.has('cols')) s.cols = p.get('cols').split(',');
  return makeState(s);
}

/** True if two states are the same view. */
export function sameState(a, b) {
  return encodeState(a) === encodeState(b);
}

/** The built-in views. They depend on the user login. */
export function builtinViews(me) {
  const views = [
    ['All', {}],
    ['Waiting on me', { filters: { waiting: ['me'] } }],
    ['Quick wins', {
      filters: {
        flags: ['trivial'], waiting: ['me', 'maintainer'], stale: ['fresh', 'conversation'],
        ci: ['green', 'pending', 'none', ''], mergeable: ['mergeable', 'trivial', 'unknown'],
      },
      toggles: { drafts: false, mine: false },
      sort: [{ col: 'wait', dir: -1 }],
    }],
    ['Ready to queue', { filters: { queue: ['ready'] }, cols: [...DEFAULT_COLS, 'approvals'] }],
    ['Serious fixes', { filters: { flags: ['serious'] }, sort: [{ col: 'wait', dir: -1 }] }],
    ['Close candidates', { filters: { flags: ['superseded', 'duplicate'] } }],
    ['Long waits', { filters: { waiting: ['me', 'maintainer'], wait: ['14-29', '30+'] } }],
    ['Waiting on author', { filters: { waiting: ['author'] } }],
    ['Unowned', { filters: { assigned: ['nobody', 'no_write'] }, toggles: { drafts: false, bots: false } }],
    ['Drafts', { filters: { state: ['draft'] }, sort: [{ col: 'updated', dir: -1 }] }],
    ['Mine', { filters: { author: [me] }, sort: [{ col: 'updated', dir: -1 }] }],
    ['Needs assessment', { filters: { stale: ['new', 'code', 'conversation'] }, toggles: { drafts: false }, group: 'stale' }],
    ['Recently closed', {
      filters: { state: ['merged', 'closed'] }, toggles: { closed: true, queue: true, snoozed: true },
      sort: [{ col: 'closed', dir: -1 }], cols: [...DEFAULT_COLS, 'closed'],
    }],
  ];
  return views.map(([name, state]) => ({ name, state: makeState(state) }));
}

// Pipeline.

const haystacks = new WeakMap();

function haystack(row) {
  let s = haystacks.get(row);
  if (s === undefined) {
    const a = row.assessment ?? {};
    s = [`#${row.number}`, row.title, row.author, ...(row.labels ?? []), a.summary, row.user?.note,
      ...(a.findings ?? []).flatMap((f) => [f.path, f.text])]
      .filter(Boolean).join('\n').toLowerCase();
    haystacks.set(row, s);
  }
  return s;
}

/** True if the row passes the show toggles. */
export function passToggles(row, toggles, ctx) {
  if (!toggles.closed && row.state !== 'open') return false;
  if (!toggles.drafts && row.is_draft && row.state === 'open') return false;
  if (!toggles.bots && row.author_is_bot) return false;
  if (!toggles.mine && row.author === ctx.me) return false;
  if (!toggles.queue && row.merge_queue) return false;
  if (!toggles.snoozed && isSnoozed(row, ctx.today)) return false;
  return true;
}

/**
 * The PR that a search names, as `{repo, number}`, or null. It finds a GitHub pull or issue URL
 * (with any trailing path, query or fragment), `owner/repo#N` or `#N`. `repo` is lower case, or
 * null for `#N`.
 */
export function parsePrRef(search) {
  const url = /github\.com\/([\w.-]+\/[\w.-]+)\/(?:pull|issues)\/(\d+)/i.exec(search);
  const short = url ?? /(?:^|\s)([\w.-]+\/[\w.-]+)?#(\d+)(?![\w#])/.exec(search);
  return short ? { repo: short[1]?.toLowerCase() ?? null, number: Number(short[2]) } : null;
}

/**
 * Filters and sorts the rows. Pinned rows come first. A search that names a PR (see `parsePrRef`)
 * matches only that PR, also when the toggles or filters hide it; another search matches all
 * words, without case.
 */
export function filterSort(rows, state, ctx) {
  ctx = { ...ctx, today: localDate(ctx.now) };
  const ref = parsePrRef(state.search);
  const words = ref ? [] : state.search.toLowerCase().split(/\s+/).filter(Boolean);
  const filters = Object.entries(state.filters).map(([c, vals]) => [COL[c], new Set(vals)]);
  const out = rows.filter((r) => (ref
    ? r.number === ref.number && (!ref.repo || r.repo.toLowerCase() === ref.repo)
    : passToggles(r, state.toggles, ctx)
      && filters.every(([col, set]) => keysOf(col, r, ctx).some((k) => set.has(k)))
      && words.every((w) => haystack(r).includes(w))));

  const keys = state.sort.map((k) => ({ col: COL[k.col], dir: k.dir }));
  const decorated = out.map((r) => ({ r, v: keys.map((k) => sortValue(k.col, r, ctx)) }));
  decorated.sort((a, b) => {
    const pa = a.r.user?.pinned ? 0 : 1, pb = b.r.user?.pinned ? 0 : 1;
    if (pa !== pb) return pa - pb;
    for (let i = 0; i < keys.length; i++) {
      const c = compare(a.v[i], b.v[i], keys[i].dir);
      if (c) return c;
    }
    return a.r.repo < b.r.repo ? -1 : a.r.repo > b.r.repo ? 1 : b.r.number - a.r.number;
  });
  return decorated.map((d) => d.r);
}

/** Compares two sort values. Empty values come last in both directions. */
function compare(a, b, dir) {
  const ea = a == null || a === '', eb = b == null || b === '';
  if (ea || eb) return ea === eb ? 0 : ea ? 1 : -1;
  return (a < b ? -1 : a > b ? 1 : 0) * dir;
}

/** The key of the group of a row, when grouped by a discrete column. */
export function groupKey(row, colId, ctx) {
  return keysOf(COL[colId], row, ctx).join(', ');
}

/**
 * Splits sorted rows into groups by a discrete column, as `[{key, label, rows}]`.
 * A row with more than one value (for example two assignees) is in the group of the joined values.
 */
export function groupRows(rows, colId, ctx) {
  const col = COL[colId];
  const groups = new Map();
  for (const r of rows) {
    const key = groupKey(r, colId, ctx);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(r);
  }
  return [...groups.entries()]
    .map(([key, rs]) => ({ key, label: key.split(', ').map((v) => valueLabel(col, v)).join(', '), rows: rs }))
    .sort((a, b) => compare(rank(col, a.key), rank(col, b.key), 1) || (a.key < b.key ? -1 : 1));
}

/** Counts each value of a discrete column over the rows, as `[[value, count]]` in sort order. */
export function valueCounts(rows, colId, ctx) {
  const col = COL[colId];
  const counts = new Map();
  for (const r of rows) for (const k of keysOf(col, r, ctx)) counts.set(k, (counts.get(k) ?? 0) + 1);
  return [...counts.entries()].sort(([a], [b]) => compare(rank(col, a), rank(col, b), 1) || (a < b ? -1 : 1));
}

/**
 * The directory tree of changed files, as `{name, dirs, files}` nodes. Each entry of `files` is
 * `{name, file}`. A directory whose only content is one directory joins it, as `a/b`.
 */
export function fileTree(files) {
  const root = { name: '', dirs: new Map(), files: [] };
  for (const file of files) {
    const parts = file.path.split('/');
    let node = root;
    for (const p of parts.slice(0, -1)) {
      if (!node.dirs.has(p)) node.dirs.set(p, { name: p, dirs: new Map(), files: [] });
      node = node.dirs.get(p);
    }
    node.files.push({ name: parts.at(-1), file });
  }
  const pack = (node) => {
    let { name, files } = node;
    let dirs = [...node.dirs.values()].map(pack);
    while (name && dirs.length === 1 && !files.length) {
      name = `${name}/${dirs[0].name}`;
      ({ dirs, files } = dirs[0]);
    }
    return { name, dirs, files };
  };
  return pack(root);
}

const HUNK = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@ ?(.*)$/;

/** True for an item of a diff that is not a diff line. */
export const isGap = (item) => !Array.isArray(item);

/**
 * The items of a file, top to bottom. A diff line is `[kind, old, new, text]`. A gap is
 * `{a, b, delta, label}`: the new lines `a` to `b - 1` are hidden, and their old line number is the
 * new one minus `delta`. Only a file with `new_lines` has gaps.
 */
export function fileItems(file) {
  const items = [];
  const gaps = file.new_lines != null;
  let next = 1;
  let delta = 0;
  for (const hunk of file.hunks) {
    const m = HUNK.exec(hunk.header);
    const count = (i) => (m[i] === undefined ? 1 : Number(m[i]));
    // A side with no line names the line before the hunk.
    const oldStart = Number(m[1]) + (count(2) === 0 ? 1 : 0);
    const newStart = Number(m[3]) + (count(4) === 0 ? 1 : 0);
    if (gaps && newStart > next) items.push({ a: next, b: newStart, delta: newStart - oldStart, label: m[5] });
    items.push(...hunk.lines);
    next = newStart + count(4);
    delta = next - (oldStart + count(2));
  }
  if (gaps && file.hunks.length && next <= file.new_lines) items.push({ a: next, b: file.new_lines + 1, delta, label: '' });
  return items;
}

/** The hunk index of each line of a file. A line that the user expanded between hunks has none. */
export const hunkIndex = (file) => new Map(file.hunks.flatMap((hunk, k) => hunk.lines.map((line) => [line, k])));

/**
 * The place of a review comment on one diff line as `{side, line, old, hunk}`, or null if GitHub
 * takes no comment there. `col` is `both` in the unified view, else `old` or `new`. `old` is the old
 * line number, or null for an added line.
 */
export function commentPlace(hunks, item, col) {
  if (!hunks.has(item) || item[0] === '\\') return null;
  const side = col === 'old' || (col === 'both' && item[0] === '-') ? 'LEFT' : 'RIGHT';
  return { side, line: side === 'LEFT' ? item[1] : item[2], old: item[1], hunk: hunks.get(item) };
}

/**
 * The target of a review comment from line `a` to line `b` (each `{i, place}`, `i` the row index;
 * in any order) as `{line, side, start_line, start_side}`, or null if GitHub takes no such range:
 * the lines are in two hunks, or the range goes from an added line down to a removed line. A range
 * that ends on side `LEFT` starts on `LEFT`, so a context line at its start takes its old number.
 */
export function commentTarget(a, b) {
  const [first, last] = a.i <= b.i ? [a, b] : [b, a];
  if (first.place.hunk !== last.place.hunk) return null;
  if (first.i === last.i) return { line: last.place.line, side: last.place.side, start_line: null, start_side: null };
  const left = last.place.side === 'LEFT';
  if (left && first.place.old == null) return null;
  return {
    line: last.place.line, side: last.place.side,
    start_line: left ? first.place.old : first.place.line, start_side: left ? 'LEFT' : first.place.side,
  };
}

/**
 * The draft of a new thread on `t` (from `commentTarget`) in the file `path`, as `{key, target, head, merge_base}`.
 * The key names the revision and lines, so each revision keeps its own text.
 */
export function threadDraft(path, t, revision) {
  const range = t.start_line != null;
  return {
    ...revision,
    key: `new:${revision.head}:${revision.merge_base}:${path}:${range ? `${t.start_side}${t.start_line}-` : ''}${t.side}${t.line}`,
    target: { path, line: t.line, side: t.side, ...(range && { start_line: t.start_line, start_side: t.start_side }) },
  };
}

/** True if a draft belongs to the loaded PR diff. Legacy drafts have no revision. */
export function draftMatches(draft, revision) {
  return !!revision?.head && !!revision.merge_base && draft?.head === revision.head && draft?.merge_base === revision.merge_base;
}

/**
 * The keys (`LEFT10`, `RIGHT12`) of each line of the file items from the start of the draft target
 * `t` to its end, on both sides. Empty if the items do not hold both ends.
 */
export function targetLines(items, t) {
  const lines = items.filter((i) => !isGap(i) && i[0] !== '\\');
  const at = (side, n) => lines.findIndex((i) => (side === 'LEFT' ? i[0] !== '+' && i[1] === n : i[0] !== '-' && i[2] === n));
  const b = at(t.side, t.line);
  const a = t.start_line != null ? at(t.start_side, t.start_line) : b;
  if (a < 0 || b < 0) return [];
  return lines.slice(Math.min(a, b), Math.max(a, b) + 1)
    .flatMap((i) => [i[0] !== '+' && `LEFT${i[1]}`, i[0] !== '-' && `RIGHT${i[2]}`]).filter(Boolean);
}

/**
 * The discussion items in order as `[item, threads]`: a review holds the threads that it started.
 * A thread whose review is not an item keeps its place.
 */
export function nestThreads(items) {
  const reviews = new Set(items.filter((i) => i.kind === 'review').map((i) => i.id));
  const nested = (i) => i.kind === 'thread' && reviews.has(i.review);
  const under = Map.groupBy(items.filter(nested), (t) => t.review);
  return items.filter((i) => !nested(i)).map((i) => [i, under.get(i.id) ?? []]);
}

/**
 * The lines of the PR diff that take a review comment, as `{LEFT, RIGHT}`. Each maps the old
 * (`LEFT`) or new (`RIGHT`) path of a file to a map from the line number to `{path, i, place}`:
 * the path of the file, the index of the line in its hunks and its `commentPlace`.
 */
export function prLines(files) {
  const out = { LEFT: new Map(), RIGHT: new Map() };
  for (const f of files) {
    const hunks = hunkIndex(f);
    const sides = { LEFT: new Map(), RIGHT: new Map() };
    f.hunks.flatMap((hunk) => hunk.lines).forEach((item, i) => {
      for (const [side, col, skip] of [['LEFT', 'old', '+'], ['RIGHT', 'new', '-']]) {
        const place = item[0] !== skip && commentPlace(hunks, item, col);
        if (place) sides[side].set(place.line, { path: f.path, i, place });
      }
    });
    // An added file has no old lines, and a deleted file no new lines.
    if (sides.LEFT.size) out.LEFT.set(f.old_path ?? f.path, sides.LEFT);
    if (sides.RIGHT.size) out.RIGHT.set(f.path, sides.RIGHT);
  }
  return out;
}

/**
 * The place in the PR diff (`pr` from `prLines`) of line `n` on `side` of a commit file with the
 * line map `map` (see `/api/commit`), as `{path, i, place}`, or as `{why}` if it has none.
 */
export function prPlace(pr, map, side, n) {
  const right = side === 'RIGHT';
  if (!map[side]) return { why: right ? 'A later commit of the PR deletes this file or changes its file type.' : 'The merge base does not have this file with this file type.' };
  const to = map[side][1][n];
  if (to == null) return { why: right ? 'A later commit of the PR changes this line.' : 'The merge base does not have this line.' };
  return pr[side].get(map[side][0])?.get(to) ?? { why: 'The PR diff at the head does not show this line.' };
}

/** The lines of a commit file by their place in the PR diff: a map from `side line path` to the commit line. */
export function commitLines(pr, map) {
  const out = new Map();
  for (const side of ['LEFT', 'RIGHT']) {
    for (const n of Object.keys(map[side]?.[1] ?? {})) {
      const at = prPlace(pr, map, side, Number(n));
      if (at.place) out.set(`${side}${at.place.line} ${at.path}`, Number(n));
    }
  }
  return out;
}

/** The PR diff target `t` on the lines of a commit file (`lines` from `commitLines`), or null if an end is not there. */
export function commitTarget(lines, t) {
  const at = (side, n) => lines.get(`${side}${n} ${t.path}`);
  const line = at(t.side, t.line);
  const start = t.start_line == null ? null : at(t.start_side, t.start_line);
  return line == null || start === undefined ? null : { ...t, line, start_line: start };
}

/**
 * True if the selected lines of a commit hold each line of the PR diff range `t` (from
 * `commentTarget`) from `a` to `b`. `images` are the places in the PR diff of the selected lines,
 * and `a`, `b` and each image are from `prPlace`. A range with its two ends on one side holds only
 * the lines of that side. `pr` is from `prLines`.
 */
export function rangeHeld(pr, a, b, t, images) {
  const [lo, hi] = [Math.min(a.i, b.i), Math.max(a.i, b.i)];
  const held = new Set(images.filter((p) => p.path === a.path).map((p) => p.i));
  const sides = t.start_side === t.side ? [t.side] : ['LEFT', 'RIGHT'];
  return sides.every((side) => [...pr[side].values()].every((lines) => [...lines.values()]
    .every((p) => p.path !== a.path || p.i < lo || p.i > hi || held.has(p.i))));
}

/** The days that a draft stays. */
const DRAFT_DAYS = 60;

/**
 * The drafts of the parsed store that are at most 60 days old at `now`. An entry of another form
 * is left out: a draft has a text and a time, and a draft of a new thread (`…:new:…`) has a target.
 */
export function liveDrafts(stored, now) {
  const target = (t) => typeof t?.path === 'string' && Number.isInteger(t.line) && ['LEFT', 'RIGHT'].includes(t.side);
  return Object.fromEntries(Object.entries(stored && typeof stored === 'object' ? stored : {}).filter(([k, d]) =>
    typeof d?.text === 'string' && now - Date.parse(d.at) <= DRAFT_DAYS * 86400000 && (!k.includes(':new:') || target(d.target))));
}

/**
 * The drafts in the `localStorage` entries `[key, text]` of an earlier version, as the body of
 * `POST /api/drafts/import`. An AI queue gets the key `agent:<review ID, or head and merge base>`.
 */
export function legacyDrafts(entries, now) {
  const out = {};
  for (const [key, text] of entries) {
    let value;
    try {
      value = JSON.parse(text);
    } catch {
      continue;
    }
    if (key === 'pr-triage.drafts') Object.assign(out, liveDrafts(value, now));
    const queue = /^pr-triage\.agent\.(.+#\d+)\.(.+)$/.exec(key);
    if (queue && value) {
      const notes = Array.isArray(value.notes) ? value.notes : [];
      out[`${queue[1]}:agent:${queue[2]}`] = { text: value.batchEdit?.text ?? value.message ?? '', notes, at: new Date(now).toISOString() };
    }
  }
  return out;
}

/** The approval of `me` on the row: `head` if it is of the head of the row, `old` if of another commit, else null. */
export function myApproval(row, me) {
  const a = (row.approvals ?? []).find((x) => x.login === me);
  return !a ? null : a.commit === row.head_sha ? 'head' : 'old';
}

/** The server checks your approval again before it sends the queue command. */
function queueKey(row, ctx) {
  if (rowState(row) !== 'open') return '';
  if (row.merge_queue) return 'queued';
  return ctx.queueCommand?.(row.repo) && row.review_decision === 'APPROVED' &&
    row.ci?.state === 'green' && row.mergeable === 'mergeable' &&
    myApproval(row, ctx.me) === 'head' ? 'ready' : '';
}

/** The text of a GitHub suggestion with the lines, in a fence longer than each backtick run in them. */
export function suggestion(lines) {
  const run = Math.max(0, ...lines.map((l) => Math.max(0, ...(l.match(/`+/g) ?? []).map((m) => m.length))));
  const fence = '`'.repeat(Math.max(3, run + 1));
  return `${fence}suggestion\n${lines.join('\n')}\n${fence}\n`;
}

/** The text of a diff line. */
export const lineText = (item) => (typeof item[3] === 'string' ? item[3] : item[3].map((t) => t[1]).join(''));

/**
 * The items with `count` lines of the gap shown: its first lines for `down`, its last lines for
 * `up`. `lines` holds each line of the new file.
 */
export function expandGap(items, gap, dir, count, lines) {
  const n = Math.min(count, gap.b - gap.a);
  const from = dir === 'up' ? gap.b - n : gap.a;
  const shown = Array.from({ length: n }, (_, k) => [' ', from + k - gap.delta, from + k, lines[from + k - 1] ?? '']);
  const rest = dir === 'up' ? { ...gap, b: from } : { ...gap, a: from + n };
  const parts = dir === 'up' ? [rest, ...shown] : [...shown, rest];
  return items.flatMap((i) => (i === gap ? parts.filter((p) => !isGap(p) || p.b > p.a) : [i]));
}

/**
 * The rows of the split view. A removed line pairs with the added line at the same place of its
 * change; `{l, r}` holds the two, and one of them can be null. Other items stay as they are; a
 * "no newline" mark goes after the pairs of its change.
 */
export function splitRows(items) {
  const rows = [];
  let dels = [];
  let adds = [];
  let marks = [];
  const flush = () => {
    for (let k = 0; k < Math.max(dels.length, adds.length); k++) rows.push({ l: dels[k] ?? null, r: adds[k] ?? null });
    rows.push(...marks);
    dels = [];
    adds = [];
    marks = [];
  };
  for (const item of items) {
    if (!isGap(item) && item[0] === '-') {
      if (adds.length) flush();
      dels.push(item);
    } else if (!isGap(item) && item[0] === '+') adds.push(item);
    else if (!isGap(item) && item[0] === '\\' && dels.length + adds.length) marks.push(item);
    else {
      flush();
      rows.push(!isGap(item) && item[0] === ' ' ? { l: item, r: item } : item);
    }
  }
  flush();
  return rows;
}

/** Each review has its own session. Standalone chat uses one session per diff. */
export function sameConversation(session, turn) {
  if (!session) return false;
  if (session.action === 'start') return turn.id === session.id || turn.review_id === session.id;
  return turn.action === 'ask' && turn.head === session.head && turn.merge_base === session.merge_base;
}

export const agentSources = '\n\nAttached sources\n';

/** Keep each question with its source. An empty question attaches context without a task. */
export function agentThreads(notes) {
  return Array.from(notes, ({ id, label, text, question, target, thread }) => ({
    id, label, text, question: question ?? '', ...(target && { target }), ...(thread && { thread }),
  }));
}

/** Recover the PR line range of a saved batch note that has only a display label. */
export function noteTarget(label) {
  const match = /^(.+) · lines? (?:([LR])(\d+) to )?([LR])(\d+) · [0-9a-f]{7}$/.exec(label);
  if (!match) return null;
  const [, path, start, first, end, last] = match;
  const side = (s) => s === 'L' ? 'LEFT' : 'RIGHT';
  return { path, side: side(end), line: Number(last),
    ...(start && { start_side: side(start), start_line: Number(first) }) };
}

/** The newest of the ISO times; missing ones are skipped. */
export const latest = (...times) => times.filter(Boolean).reduce((a, b) => (a && Date.parse(a) >= Date.parse(b) ? a : b), null);
