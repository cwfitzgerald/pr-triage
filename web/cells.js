// Table cell renderers, one for each column id.

import { h, extLink, age, stamp, avatar } from './dom.js';
import {
  LABELS, effClass, effWaiting, classOverridden, waitingOverridden, waitingKey, waitDays, rowState, mergeKey,
  valueLabel, COL, authorType, assignedKey, permTier, permOf,
} from './model.js';

const num = (n) => n ?? 0;
const pm = (x) => `+${num(x?.add)} −${num(x?.del)}`;

/** `+A −D` with the additions and deletions colored. */
function locCell(row, cls) {
  const x = row.loc?.[cls];
  if (cls === 'test' && !x?.add && !x?.del) return '';
  return h('span', { class: `loc-${cls}`, title: locDetail(row) },
    h('span', { class: 'add' }, `+${num(x?.add)}`), ' ', h('span', { class: 'del' }, `\u2212${num(x?.del)}`));
}

/** One line for each class of lines, for a tooltip. */
export function locDetail(row) {
  return ['source', 'test', 'generated'].map((c) => `${c}: ${pm(row.loc?.[c])}`).join('\n');
}

/** Text that is cut with an ellipsis, with the full text in the tooltip. */
function clip(text) {
  return text ? h('span', { class: 'clip', title: text }, text) : '';
}

/** A small marker that the user override differs from the assessment. */
function overrideMark(assessed) {
  return h('span', { class: 'ovr', title: `User override. Assessment: ${assessed ?? 'none'}` }, '✎');
}

/**
 * A login with its picture, colored by permission tier (`write`, `triage` or none). The user shows
 * as an emphasized "you". `bare` leaves out the login text of others.
 */
export function person(login, me, tier, bare = false) {
  if (login === me) return h('span', { class: 'person' }, avatar(login), h('b', { class: 'you' }, 'you'));
  return h('span', { class: tier ? `person tier-${tier}` : 'person', title: tier ? `${login} (${tier})` : login }, avatar(login), !bare && login);
}

/** People of a repo in one cell. With more than one, only the pictures (and "you") show. */
export function people(list, ctx, repo) {
  return list.map((l) => person(l, ctx.me, permTier(permOf(ctx, repo, l)), list.length > 1));
}

/** The author, colored by tier, with a marker for first-time authors. */
function authorCell(row, ctx) {
  const t = authorType(row);
  return h('span', { class: t === 'bot' ? 'bot' : '' },
    person(row.author, ctx.me, t === 'write' || t === 'triage' ? t : null),
    (t === 'first_timer' || t === 'first_pr') && h('span', { class: 'first', title: LABELS.authorType[t] }, '\u2726'));
}

function chip(vocab, value, cls) {
  return value == null || value === '' ? '' : h('span', { class: `chip ${cls}-${value}` }, LABELS[vocab]?.[value] ?? value);
}

function waitingCell(row, ctx) {
  const w = effWaiting(row);
  if (!w) {
    const k = waitingKey(row, ctx);
    return h('span', { class: 'mech', title: 'No assessment. Waiting state from GitHub events.' },
      k === 'me' ? 'you' : LABELS.waiting[k] ?? k);
  }
  const who = w.who ?? [];
  const a = row.assessment?.waiting_on;
  return h('span', { class: `wk wk-${w.kind}`, title: [w.kind, w.why].filter(Boolean).join(': ') },
    who.length ? people(who, ctx, row.repo) : LABELS.waiting[w.kind] ?? w.kind,
    waitingOverridden(row) && overrideMark(a ? `${a.kind} ${(a.who ?? []).join(', ')}` : null));
}

function waitCell(row, ctx) {
  const d = waitDays(row, ctx);
  if (d == null) return '';
  const k = waitingKey(row, ctx);
  const urgent = k === 'me' || k === 'maintainer';
  const cls = !urgent ? 'wait-other' : d >= 30 ? 'wait-30' : d >= 14 ? 'wait-14' : '';
  return h('span', { class: cls, title: `Since ${stamp(row.wait_since)} (${row.wait_rule ?? ''})` }, `${d}d`);
}

function ciCell(row) {
  const c = row.ci ?? {};
  const text = { green: '✓', red: `✗${c.failed ? ` ${c.failed}` : ''}`, pending: '…' }[c.state] ?? '';
  return text && h('span', { class: `ci-${c.state}`, title: `CI ${c.state}${c.failed ? `, ${c.failed} failed` : ''}` }, text);
}

function mergeCell(row) {
  const k = mergeKey(row);
  const files = row.conflict_files ?? [];
  const title = files.length ? `Conflicts:\n${files.join('\n')}` : valueLabel(COL.mergeable, k);
  if (k === 'mergeable') return h('span', { class: 'mrg-mergeable', title }, '✓');
  if (k === 'unknown') return h('span', { class: 'mrg-unknown', title }, '?');
  if (k === 'trivial') return h('span', { class: 'clip mrg-trivial', title }, files.map((f) => f.split('/').pop()).join(', ') || 'trivial');
  return h('span', { class: `chip mrg-${k}`, title }, 'conflict');
}

function approvalsCell(row, ctx) {
  const tier = (l) => permTier(permOf(ctx, row.repo, l));
  const ap = row.approvals ?? [];
  const cr = row.changes_requested ?? [];
  return [
    ap.map((a) => h('span', { class: `person${a.counts ? '' : ' weak'}${tier(a.login) ? ` tier-${tier(a.login)}` : ''}`, title: a.counts ? `${a.login} approved` : `${a.login} approved (does not count)` }, avatar(a.login))),
    cr.map((l) => h('span', { class: `person changes${tier(l) ? ` tier-${tier(l)}` : ''}`, title: `${l} requested changes` }, avatar(l))),
  ];
}

const ageCell = (field) => (r, ctx) => h('span', { title: stamp(r[field]) }, age(r[field], ctx.now));

/** Renderers by column id. Each returns a node, a string or an array of these. */
export const CELLS = {
  pin: (r, ctx) => h('button', {
    class: r.user?.pinned ? 'pin on' : 'pin', title: r.user?.pinned ? 'Unpin' : 'Pin',
    'aria-pressed': String(!!r.user?.pinned), onclick: () => ctx.patch(r, { pinned: !r.user?.pinned }),
  }, r.user?.pinned ? '★' : '☆'),
  number: (r) => extLink(r.url, `${r.number}`),
  title: (r) => [
    h('span', { class: 'title' }, extLink(r.url, r.title)),
    rowState(r) !== 'open' && h('span', { class: `chip state-${rowState(r)}` }, rowState(r)),
    r.merge_queue && h('span', { class: 'chip state-queued' }, 'queued'),
    r.user?.note && h('span', { class: 'chip note', title: r.user.note }, 'note'),
  ],
  author: authorCell,
  authorType: (r) => chip('authorType', authorType(r), 'at'),
  loc: (r) => locCell(r, 'source'),
  tloc: (r) => locCell(r, 'test'),
  waiting: waitingCell,
  wait: waitCell,
  assignees: (r, ctx) => people(r.assignees ?? [], ctx, r.repo),
  assigned: (r, ctx) => chip('assigned', assignedKey(r, ctx), 'asg'),
  class: (r) => [chip('classification', effClass(r), 'cls'),
    classOverridden(r) && overrideMark(LABELS.classification[r.assessment?.classification] ?? r.assessment?.classification)],
  impact: (r) => [chip('impact', r.assessment?.impact, 'imp'),
    r.assessment?.serious_fix && h('span', { class: 'chip fix', title: 'Serious fix' }, 'fix')],
  effort: (r) => chip('effort', r.assessment?.review_effort, 'eff'),
  next: (r) => clip(r.assessment?.next_action),
  area: (r, ctx) => (r.areas ?? []).map((a) => h('span', { class: 'chip area', style: `--h:${ctx.areaHue(a)}` }, a)),
  ci: ciCell,
  mergeable: mergeCell,
  approvals: approvalsCell,
  agent: (r) => (r.agent_disclosure === 'none' ? '' : chip('agent', r.agent_disclosure, 'agent')),
  stale: (r) => (r.stale === 'fresh' ? '' : chip('stale', r.stale, 'st')),
  opened: ageCell('created_at'),
  updated: ageCell('updated_at'),
  state: (r) => chip('state', rowState(r), 'state'),
  serious: (r) => (r.assessment?.serious_fix ? 'yes' : ''),
  labels: (r) => clip((r.labels ?? []).join(', ')),
  repo: (r) => r.repo,
  closed: ageCell('closed_at'),
};
