// Table cell renderers, one for each column id.

import { h, extLink, age, stamp } from './dom.js';
import {
  LABELS, effClass, effWaiting, classOverridden, waitingOverridden, waitingKey, waitDays, rowState, valueLabel, COL,
} from './model.js';

const num = (n) => n ?? 0;
const pm = (x) => `+${num(x?.add)} −${num(x?.del)}`;

/** `+A −D` for source plus test. */
export function locText(row) {
  const s = row.loc?.source ?? {}, t = row.loc?.test ?? {};
  return pm({ add: num(s.add) + num(t.add), del: num(s.del) + num(t.del) });
}

/** One line for each class of lines, for a tooltip. */
export function locDetail(row) {
  return ['source', 'test', 'generated'].map((c) => `${c}: ${pm(row.loc?.[c])}`).join('\n');
}

/** A small marker that the user override differs from the assessment. */
function overrideMark(assessed) {
  return h('span', { class: 'ovr', title: `User override. Assessment: ${assessed ?? 'none'}` }, '✎');
}

/** Logins, with the user as an emphasized "you". */
function logins(list, me) {
  const out = [];
  for (const l of list) {
    if (out.length) out.push(', ');
    out.push(l === me ? h('b', { class: 'you' }, 'you') : l);
  }
  return out;
}

function enumCell(vocab, value, cls) {
  return value == null || value === '' ? '' : h('span', { class: `${cls}-${value}` }, LABELS[vocab]?.[value] ?? value);
}

/** The text of the waiting-on cell: "you", else logins, else the kind. */
function waitingCell(row, ctx) {
  const w = effWaiting(row);
  if (!w) {
    const k = waitingKey(row, ctx);
    return h('span', { class: 'mech', title: 'No assessment. Waiting state from GitHub events.' },
      k === 'me' ? 'you' : LABELS.waiting[k] ?? k);
  }
  const who = w.who ?? [];
  const body = who.includes(ctx.me) ? [h('b', { class: 'you' }, 'you'), who.length > 1 ? ` +${who.length - 1}` : '']
    : who.length ? logins(who, ctx.me) : LABELS.waiting[w.kind] ?? w.kind;
  const a = row.assessment?.waiting_on;
  return h('span', { title: [w.kind, w.why].filter(Boolean).join(': ') },
    body, waitingOverridden(row) && overrideMark(a ? `${a.kind} ${(a.who ?? []).join(', ')}` : null));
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
  const text = { green: '✓', red: `✗${c.failed ? ` ${c.failed}` : ''}`, pending: '…', none: '' }[c.state] ?? '';
  return h('span', { class: `ci-${c.state}`, title: `CI ${c.state ?? ''}${c.failed ? `, ${c.failed} failed` : ''}` }, text);
}

function approvalsCell(row, ctx) {
  const ap = row.approvals ?? [];
  const counting = ap.filter((a) => a.counts).length;
  const cr = row.changes_requested ?? [];
  const title = [
    ap.length && `Approved: ${ap.map((a) => a.login + (a.counts ? '' : ' (does not count)')).join(', ')}`,
    cr.length && `Changes requested: ${cr.join(', ')}`,
    row.review_decision && valueLabel(COL.approvals, row.review_decision),
  ].filter(Boolean).join('\n');
  return h('span', { title },
    ap.length ? `✓${counting}${ap.length > counting ? `+${ap.length - counting}` : ''}` : '',
    cr.length ? h('span', { class: 'bad' }, ` ✗${cr.length}`) : '');
}

/** Renderers by column id. Each returns a node, a string or an array of these. */
export const CELLS = {
  pin: (r, ctx) => h('button', {
    class: r.user?.pinned ? 'pin on' : 'pin', title: r.user?.pinned ? 'Unpin' : 'Pin',
    'aria-pressed': String(!!r.user?.pinned), onclick: () => ctx.patch(r, { pinned: !r.user?.pinned }),
  }, r.user?.pinned ? '★' : '☆'),
  number: (r) => extLink(r.url, `${r.number}`),
  title: (r) => [
    extLink(r.url, r.title),
    rowState(r) !== 'open' && h('span', { class: `tag state-${rowState(r)}` }, rowState(r)),
    r.merge_queue && h('span', { class: 'tag' }, 'queued'),
    r.user?.note && h('span', { class: 'tag note', title: r.user.note }, 'note'),
  ],
  author: (r, ctx) => h('span', { class: r.author_is_bot ? 'bot' : r.author_is_maintainer ? 'maint' : '' },
    r.author === ctx.me ? h('b', { class: 'you' }, 'you') : r.author),
  loc: (r) => h('span', { title: locDetail(r) }, locText(r),
    h('span', { class: 'test' }, ` (${pm(r.loc?.test)})`)),
  waiting: waitingCell,
  wait: waitCell,
  assignees: (r, ctx) => logins(r.assignees ?? [], ctx.me),
  class: (r) => {
    const c = effClass(r);
    return [enumCell('classification', c, 'cls'),
      classOverridden(r) && overrideMark(LABELS.classification[r.assessment?.classification] ?? r.assessment?.classification)];
  },
  impact: (r) => [enumCell('impact', r.assessment?.impact, 'imp'),
    r.assessment?.serious_fix && h('span', { class: 'tag fix', title: 'Serious fix' }, 'fix')],
  effort: (r) => enumCell('effort', r.assessment?.review_effort, 'eff'),
  next: (r) => h('span', { class: 'clip', title: r.assessment?.next_action ?? '' }, r.assessment?.next_action ?? ''),
  area: (r) => r.area ?? '',
  ci: ciCell,
  mergeable: (r) => (r.mergeable === 'mergeable' ? '' : enumCell('mergeable', r.mergeable, 'mrg')),
  approvals: approvalsCell,
  agent: (r) => (r.agent_disclosure === 'none' ? '' : enumCell('agent', r.agent_disclosure, 'agent')),
  stale: (r) => (r.stale === 'fresh' ? '' : enumCell('stale', r.stale, 'st')),
  opened: (r, ctx) => h('span', { title: stamp(r.created_at) }, age(r.created_at, ctx.now)),
  updated: (r, ctx) => h('span', { title: stamp(r.updated_at) }, age(r.updated_at, ctx.now)),
  state: (r) => enumCell('state', rowState(r), 'state'),
  serious: (r) => (r.assessment?.serious_fix ? 'yes' : ''),
  labels: (r) => (r.labels ?? []).join(', '),
  repo: (r) => r.repo,
  closed: (r, ctx) => h('span', { title: stamp(r.closed_at) }, age(r.closed_at, ctx.now)),
};
