// Table cell renderers, one for each column id.

import { h, extLink, age, stamp, avatar, safeUrl } from './dom.js';
import {
  LABELS, effWaiting, waitingOverridden, waitingKey, waitStart, waitDays, rowState, mergeKey,
  valueLabel, COL, authorType, assignedKey, permTier, permOf, isSnoozed, SHORT, outsideAuthor, plural,
} from './model.js';

const num = (n) => n ?? 0;

/** `+A −D` of a `{add, del}` count, with the additions and deletions colored; a zero count is muted. */
export function plusMinus(x, attrs) {
  const part = (cls, sign, n) => h('span', { class: n ? cls : `${cls} zero` }, `${sign}${n}`);
  return h('span', attrs, part('add', '+', num(x?.add)), ' ', part('del', '\u2212', num(x?.del)));
}

function locCell(row, cls) {
  const x = row.loc?.[cls];
  if (cls !== 'source' && !x?.add && !x?.del) return '';
  return plusMinus(x, { title: locDetail(row) });
}

/** One line for each class of lines, for a tooltip. */
function locDetail(row) {
  return ['source', 'test', 'generated'].map((c) => `${c}: +${num(row.loc?.[c]?.add)} \u2212${num(row.loc?.[c]?.del)}`).join('\n');
}

/** A small marker that the user override differs from the assessment. */
function overrideMark(assessed) {
  return h('span', { class: 'ovr', title: `User override. Assessment: ${assessed ?? 'none'}` }, '✎');
}

/** People in a list after the first ones show as "+N". */
const MAX_PEOPLE = 4;

/**
 * One person: the picture, then the login colored by permission tier (`write`, `triage` or none).
 * The login of the user is emphasized. `url` is a picture URL; `tag` follows the login.
 */
function person(login, { me, tier, url, title, cls = '', tag } = {}) {
  return h('span', { class: `person ${cls}${tier ? ` tier-${tier}` : ''}${login === me ? ' me' : ''}`, title: title ?? (tier ? `${login} (${tier})` : login) },
    avatar(login, url), login === me ? h('b', { class: 'you' }, login) : h('span', { class: 'login' }, login), tag);
}

/**
 * People of a repo, at most `MAX_PEOPLE`; the rest show as "+N" with the logins in the tooltip.
 * In a table row, two people or more show as pictures only. `extra(login)` gives more `person` options.
 */
export function people(list, ctx, repo, extra = () => ({})) {
  const rest = list.slice(MAX_PEOPLE);
  return h('span', { class: list.length > 1 ? 'people many' : 'people' },
    list.slice(0, MAX_PEOPLE).map((l) => person(l, { me: ctx.me, tier: permTier(permOf(ctx, repo, l)), ...extra(l) })),
    rest.length > 0 && h('span', { class: 'more-people', title: rest.join('\n') }, `+${rest.length}`));
}

/** The assignees as a button that opens the assignee picker. `none` shows for no assignee, and `label` before the people. */
export function assigneesButton(row, ctx, none = '+', label = null) {
  return h('button', { class: label ? 'assign-btn panel-assignees' : 'assign-btn', title: 'Change the assignees', onclick: (e) => ctx.assign(e.currentTarget, row) },
    label && h('span', { class: 'muted' }, label),
    row.assignees?.length ? people(row.assignees, ctx, row.repo) : h('span', { class: 'muted' }, none));
}

/** The author, with a tag for bots and first-time authors. */
function authorCell(row, ctx) {
  const t = authorType(row);
  const tag = t === 'bot' ? h('span', { class: 'chip at-bot tag' }, 'bot')
    : (t === 'first_timer' || t === 'first_pr') && h('span', { class: 'first', title: LABELS.authorType[t] }, t === 'first_timer' ? '\u{1F331}' : '\u2726');
  return person(row.author, {
    me: ctx.me, tier: t === 'write' || t === 'triage' ? t : null, url: safeUrl(row.author_avatar_url), tag,
  });
}

/** A chip of a discrete value. A value with a short form shows it in a narrow column. `help` is the tooltip, after the name. */
function chip(vocab, value, cls, help) {
  if (value == null || value === '') return '';
  const label = LABELS[vocab]?.[value] ?? value;
  const short = SHORT[vocab]?.[value];
  if (!short) return h('span', { class: `chip ${cls}-${value}`, title: help }, label);
  // Short forms of one or two letters get a chip of fixed width.
  return twoForm(`${cls}-${value} letter${short.length}`, help ? `${label}\n${help}` : label, label, short);
}

/**
 * The people the PR waits on, the PR author if it waits on the author, else a chip of the kind;
 * then `· need`. The hover is `why`, as plain text. With no assessment, or on a draft, the state
 * from GitHub events shows in the weaker `mech` style.
 */
function waitingCell(row, ctx) {
  const w = effWaiting(row, ctx);
  const kind = w ? w.kind : waitingKey(row, ctx);
  const who = w ? w.who ?? [] : kind === 'me' ? [ctx.me] : [];
  const mech = w ? '' : ' mech';
  const title = w ? w.why || null : 'No assessment. Waiting state from GitHub events.';
  const a = row.assessment?.waiting_on;
  const body = who.length ? people(who, ctx, row.repo)
    : kind === 'author' ? people([row.author], ctx, row.repo)
      : twoForm(`wk-${kind}`, null, LABELS.waiting[kind] ?? kind, SHORT.waiting[kind] ?? kind);
  return h('span', { class: `wk${mech}`, title },
    body, w?.need && h('span', { class: 'need' }, ` \u00b7 ${w.need}`),
    waitingOverridden(row) && overrideMark(a ? `${a.kind} ${(a.who ?? []).join(', ')}` : null));
}

/** The URL of PR `number` of the repository of `row` on GitHub. */
const prUrl = (row, number) => `https://github.com/${row.repo}/pull/${Number(number)}`;

/**
 * A link to the PR that supersedes or duplicates this one: to its row if the table has it, else to
 * GitHub. A modified click opens GitHub.
 */
export function closeLink(row, ctx, text) {
  const by = Number(row.assessment.close.by);
  const key = `${row.repo}#${by}`;
  const link = extLink(prUrl(row, by), text);
  link.addEventListener('click', (e) => {
    if (!ctx.rowsByKey?.has(key) || e.metaKey || e.ctrlKey || e.shiftKey) return;
    e.preventDefault();
    ctx.reveal(key);
  });
  return link;
}

/** The hover text of a verdict of the model on a PR by an outside author. */
export const CLAIM = 'Model claim on a PR by an outside author. Read the diff.';

/**
 * The chips of the flags of the assessment, with the reason, the quote or the findings as the hover
 * text. `Trivial` and `Serious` take the weaker `mech` style on a PR by an outside author.
 */
export function flagChips(row, ctx) {
  const a = row.assessment;
  if (!a) return [];
  const claim = outsideAuthor(row) ? ' mech' : '';
  const verdict = (v, cls, label) => v?.verdict && h('span', {
    class: `chip ${cls}${claim}`, title: claim ? `${v.reason}\n${CLAIM}` : v.reason,
  }, label);
  const close = a.close && a.close.kind !== 'none' && a.close.by;
  return [
    verdict(a.trivial, 'flag-trivial', 'Trivial'),
    verdict(a.serious_fix, 'flag-serious', 'Serious'),
    a.injection?.verdict && h('span', { class: 'chip flag-injection', title: a.injection.quote }, 'Injection?'),
    close && h('span', { class: 'chip flag-close', title: a.close.reason },
      closeLink(row, ctx, `${a.close.kind === 'duplicate' ? 'Duplicate of' : 'Superseded by'} #${Number(a.close.by)}`)),
    a.findings?.length > 0 && h('span', { class: 'chip flag-findings', title: a.findings.map((f) => f.text).join('\n') },
      plural(a.findings.length, 'finding')),
  ].filter(Boolean);
}

function waitCell(row, ctx) {
  const d = waitDays(row, ctx);
  if (d == null) return '';
  const k = waitingKey(row, ctx);
  const urgent = k === 'me' || k === 'maintainer';
  const start = waitStart(row, ctx);
  const cls = !urgent ? 'wait-other' : d >= 30 ? 'wait-30' : d >= 14 ? 'wait-14' : '';
  return h('span', { class: cls, title: `Since ${stamp(start.since)} (${LABELS.waitRule[start.rule] ?? start.rule ?? ''})` }, `${d}d`);
}

/** A chip with a full and a short text; a narrow column shows the short one. */
function twoForm(cls, title, long, short) {
  return h('span', { class: `chip ${cls}`, title }, h('span', { class: 'long' }, long), h('span', { class: 'short' }, short));
}

function ciCell(row) {
  const c = row.ci ?? {};
  const title = `CI ${c.state}${c.failed ? `, ${c.failed} failed` : ''}`;
  const long = { green: '\u2713 green', red: c.failed ? `${c.failed} failed` : 'failed', pending: 'pending' }[c.state];
  return long ? twoForm(`ci-${c.state}`, title, long, SHORT.ci[c.state] + (c.state === 'red' && c.failed ? c.failed : '')) : '';
}

function mergeCell(row) {
  const k = mergeKey(row);
  const files = row.conflict_files ?? [];
  const title = [valueLabel(COL.mergeable, k), ...files].join('\n');
  const long = {
    mergeable: '\u2713 clean', unknown: 'unknown', code: 'conflict', conflict: 'conflict',
    trivial: files.length === 1 ? files[0].split('/').pop() : `${files.length} files`,
  }[k];
  return twoForm(`mrg-${k}`, title, long, SHORT.merge[k]);
}

/** Approvers, then people who requested changes, in the people layout. */
function approvalsCell(row, ctx) {
  const ap = new Map((row.approvals ?? []).map((a) => [a.login, a.counts]));
  const cr = row.changes_requested ?? [];
  return people([...ap.keys(), ...cr.filter((l) => !ap.has(l))], ctx, row.repo, (l) => (ap.has(l)
    ? { cls: ap.get(l) ? '' : 'weak', title: `${l} approved${ap.get(l) ? '' : ' (does not count)'}` }
    : { cls: 'changes', title: `${l} requested changes` }));
}

/** GitHub label colors: 6 hex digits, no `#`. */
const HEX6 = /^[0-9a-f]{6}$/i;

/**
 * The labels as GitHub-style pills in the label colors. `--lc` is the color and `--lt` the text
 * color for a filled pill (black or white by luminance); the CSS makes the dark theme tint.
 */
export function labelPills(row) {
  const labels = row.labels ?? [];
  if (!labels.length) return '';
  return h('span', { class: 'chips', title: labels.join(', ') }, labels.map((l) => {
    const c = row.label_colors?.[l];
    if (!HEX6.test(c ?? '')) return h('span', { class: 'gh-label' }, l);
    const [r, g, b] = [0, 2, 4].map((i) => parseInt(c.slice(i, i + 2), 16));
    // GitHub's perceived lightness and threshold.
    const light = (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255 > 0.453;
    return h('span', { class: 'gh-label', style: `--lc:#${c};--lt:${light ? '#000' : '#fff'}` }, l);
  }));
}

const ageCell = (field) => (r, ctx) => h('span', { title: stamp(r[field]) }, age(r[field], ctx.now));

const STALE_HELP = {
  new: 'No assessment yet.',
  code: 'The code changed after the assessment.',
  conversation: 'The conversation changed after the assessment.',
};

const snoozeText = (r) => [r.user.snoozed_until && `through ${r.user.snoozed_until.slice(0, 10)}`,
  r.user.snooze_until_change && 'until the PR changes'].filter(Boolean).join(', ');

function agentChip(row, ctx) {
  const review = ctx.agent(row);
  if (!review) return null;
  const label = review.head === row.head_sha ? review.status : 'older diff';
  return h('button', { class: 'chip note', title: 'Open the AI review', onclick: () => ctx.openPanel(row, 'agent') }, 'AI review · ' + label);
}

/** Renderers by column id. Each returns a node, a string or an array of these. */
export const CELLS = {
  pin: (r, ctx) => h('button', {
    class: r.user?.pinned ? 'pin on' : 'pin', title: r.user?.pinned ? 'Unpin' : 'Pin',
    'aria-pressed': String(!!r.user?.pinned), onclick: () => ctx.patch(r, { pinned: !r.user?.pinned }),
  }, r.user?.pinned ? '★' : '☆'),
  number: (r, ctx) => {
    const mark = ctx.assessState?.(r);
    return [mark && h('span', { class: `assess-mark ${mark}`, title: `Triage pass: ${mark}` }, mark === 'running' ? '●' : '○'), extLink(r.url, `${r.number}`)];
  },
  title: (r, ctx) => h('span', { class: 'title-cell' },
    agentChip(r, ctx),
    h('span', { class: 'title' }, r.title),
    rowState(r) !== 'open' && h('span', { class: `chip state-${rowState(r)}` }, rowState(r)),
    r.state === 'open' && r.merge_queue && h('span', { class: 'chip state-queued' }, 'queued'),
    r.state === 'open' && isSnoozed(r, ctx.today) && h('span', { class: 'chip snoozed', title: snoozeText(r) }, 'snoozed'),
    r.stale !== 'fresh' && !r.is_draft && chip('stale', r.stale, 'st', STALE_HELP[r.stale]),
    r.user?.note && h('span', { class: 'chip note', title: r.user.note }, 'note'),
    h('span', { class: 'title-btns' }, [['discussion', 'Discussion'], ['diff', 'Diff']].map(([id, label]) =>
      h('button', { class: `icon icon-${id}`, title: label, 'aria-label': label, onclick: () => ctx.openPanel(r, id) })),
    extLink(r.url, h('span', { class: 'icon icon-github', title: 'Open on GitHub', role: 'img', 'aria-label': 'Open on GitHub' })),
    h('button', { class: `icon icon-refresh${ctx.refreshing(r) ? ' busy' : ''}`, title: 'Read the facts again from GitHub', 'aria-label': 'Refresh', onclick: () => ctx.refresh(r) }))),
  author: authorCell,
  authorType: (r) => chip('authorType', authorType(r), 'at'),
  loc: (r) => locCell(r, 'source'),
  tloc: (r) => locCell(r, 'test'),
  gloc: (r) => locCell(r, 'generated'),
  waiting: waitingCell,
  wait: waitCell,
  assignees: assigneesButton,
  assigned: (r, ctx) => chip('assigned', assignedKey(r, ctx), 'asg'),
  flags: (r, ctx) => h('span', { class: 'chips' }, flagChips(r, ctx)),
  area: (r, ctx) => r.areas?.length > 0 && h('span', { class: 'chips', title: r.areas.join(', ') },
    r.areas.map((a) => h('span', { class: 'chip area', style: `--h:${ctx.areaHue(a)}` }, a))),
  ci: ciCell,
  mergeable: mergeCell,
  approvals: approvalsCell,
  queue: (r, ctx) => LABELS.queue[COL.queue.key(r, ctx)] ?? '',
  agent: (r) => (r.agent_disclosure === 'none' ? '' : chip('agent', r.agent_disclosure, 'agent')),
  stale: (r) => (r.stale === 'fresh' || r.is_draft ? '' : chip('stale', r.stale, 'st', STALE_HELP[r.stale])),
  opened: ageCell('created_at'),
  updated: ageCell('updated_at'),
  state: (r) => chip('state', rowState(r), 'state'),
  labels: labelPills,
  repo: (r) => r.repo,
  closed: ageCell('closed_at'),
};
