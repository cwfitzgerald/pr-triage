// The expanded area of a row: assessment text, findings, related PRs, facts, history and user controls.

import { h, extLink, markdown, stamp } from './dom.js';
import { LABELS, rowKey, valueLabel, COL } from './model.js';
import { locDetail } from './cells.js';

/** A titled section, or null if it has no content. */
function section(title, ...body) {
  const content = body.flat().filter((x) => x != null && x !== false && x !== '');
  return content.length ? h('section', null, h('h3', null, title), content) : null;
}

function summary(row) {
  const a = row.assessment;
  if (!a) return h('section', null, h('p', { class: 'muted' }, 'No assessment.'));
  return section('Summary',
    h('p', null, a.summary ?? ''),
    a.next_action && h('p', null, h('b', null, 'Next action: '), a.next_action),
    a.waiting_on?.why && h('p', null, h('b', null, 'Waiting: '), a.waiting_on.why));
}

function discussion(row) {
  const d = row.assessment?.discussion;
  return d ? section('Discussion', markdown(d)) : null;
}

function findings(row) {
  const list = row.assessment?.findings ?? [];
  if (!list.length) return null;
  return section('Findings', h('ul', { class: 'findings' }, list.map((f) => h('li', null,
    h('span', { class: `sev sev-${f.severity}` }, f.severity ?? ''), ' ',
    f.path && h('code', null, f.line != null ? `${f.path}:${f.line}` : f.path), ' ',
    markdown(f.text, true), ' ',
    f.basis && h('span', { class: 'muted' }, `(${f.basis})`)))));
}

function related(row, ctx) {
  const list = row.assessment?.related ?? [];
  if (!list.length) return null;
  return section('Related', h('ul', null, list.map((rel) => {
    const key = `${row.repo}#${rel.number}`;
    const other = ctx.rowsByKey.get(key);
    // Goes to the row if the current filters show it, else to GitHub.
    const link = extLink(other?.url ?? `https://github.com/${row.repo}/pull/${rel.number}`, `#${rel.number}`);
    link.addEventListener('click', (e) => {
      if (!ctx.isShown(key)) return;
      e.preventDefault();
      ctx.reveal(key);
    });
    return h('li', null, h('span', { class: 'muted' }, `${rel.relation} `), link,
      other && ` ${other.title}`, rel.note && h('span', { class: 'muted' }, ` — ${rel.note}`));
  })));
}

function facts(row) {
  const a = row.assessment;
  const list = (xs) => (xs?.length ? xs.join(', ') : '');
  const pairs = [
    ['Labels', list(row.labels)],
    ['Review requests', list(row.review_requests)],
    ['Approvals', list((row.approvals ?? []).map((x) => x.login + (x.counts ? '' : ' (does not count)')))],
    ['Changes requested', list(row.changes_requested)],
    ['Review decision', row.review_decision ? valueLabel(COL.approvals, row.review_decision) : ''],
    ['Base branch', row.base_ref],
    ['Files changed', row.files_changed],
    ['Lines', h('pre', null, locDetail(row))],
    ['Wait', row.wait_since && `${row.wait_rule ?? ''} since ${stamp(row.wait_since)}`],
    ['Waiting (GitHub)', row.mech_waiting],
    ['CI', row.ci?.state && `${row.ci.state}${row.ci.failed ? `, ${row.ci.failed} failed` : ''}`],
    ['Mergeable', row.mergeable],
    ['Agent disclosure', row.agent_disclosure],
    ['Opened', stamp(row.created_at)],
    ['Last human activity', stamp(row.last_human_activity_at)],
    ['Closed', stamp(row.closed_at)],
    ['Head', row.head_sha && h('code', { title: row.head_sha }, row.head_sha.slice(0, 12))],
    ['Stale', valueLabel(COL.stale, row.stale ?? '')],
    ['Assessed', a && stamp(a.assessed_at)],
    ['Assessed head', a?.head_sha && h('code', { title: a.head_sha }, a.head_sha.slice(0, 12))],
    ['Depth', a?.depth],
    ['Model', a?.model],
    ['Imported', a?.imported && 'yes'],
  ].filter(([, v]) => v != null && v !== '' && v !== false);
  return section('Facts', h('dl', { class: 'facts' }, pairs.map(([k, v]) => [h('dt', null, k), h('dd', null, v)])));
}

function history(row, ctx) {
  const key = rowKey(row);
  const loaded = ctx.history.get(key);
  if (!loaded) {
    return section('History', h('button', { onclick: () => ctx.loadHistory(row) }, 'Load assessment history'));
  }
  if (loaded.error) return section('History', h('p', { class: 'bad' }, loaded.error));
  if (!loaded.assessments.length) return section('History', h('p', { class: 'muted' }, 'No assessments.'));
  return section('History', h('ol', { class: 'history' }, loaded.assessments.map((a) => h('li', null,
    h('details', null,
      h('summary', null,
        `${stamp(a.assessed_at)} · ${a.depth ?? ''} · ${LABELS.classification[a.classification] ?? a.classification ?? ''}`
        + ` · ${a.waiting_on?.kind ?? ''}${a.waiting_on?.who?.length ? ` (${a.waiting_on.who.join(', ')})` : ''}`
        + `${a.model ? ` · ${a.model}` : ''}${a.imported ? ' · imported' : ''}`),
      a.next_action && h('p', null, h('b', null, 'Next action: '), a.next_action),
      h('p', null, a.summary ?? ''),
      a.discussion && markdown(a.discussion))))));
}

const WAITING_KINDS = ['maintainer', 'author', 'ci', 'external', 'nobody'];

function options(vocab, current, none) {
  return [h('option', { value: '', selected: current == null }, none),
    Object.entries(LABELS[vocab]).map(([v, label]) => h('option', { value: v, selected: v === current }, label))];
}

/** Controls for the user state. Each control sends a `PATCH` of its own fields. */
function controls(row, ctx) {
  const u = row.user ?? {};
  const a = row.assessment;
  const patch = (body) => ctx.patch(row, body);

  const note = h('textarea', { rows: 3, placeholder: 'Note', value: u.note ?? '' });
  const saveNote = () => patch({ note: note.value });
  note.addEventListener('keydown', (e) => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) saveNote(); });

  const aClass = a ? LABELS.classification[a.classification] ?? a.classification : 'none';
  const cls = h('select', { onchange: () => patch({ override_classification: cls.value || null }) },
    options('classification', u.override_classification, `Assessment (${aClass})`));

  const ow = u.override_waiting_on;
  const aw = a?.waiting_on;
  const wKind = h('select', null, h('option', { value: '', selected: !ow }, `Assessment (${aw?.kind ?? 'none'})`),
    WAITING_KINDS.map((k) => h('option', { value: k, selected: ow?.kind === k }, k)));
  const wWho = h('input', { type: 'text', placeholder: 'logins, comma separated', value: (ow?.who ?? []).join(', ') });
  const wWhy = h('input', { type: 'text', placeholder: 'why', value: ow?.why ?? '' });
  const saveWaiting = () => patch({
    override_waiting_on: wKind.value
      ? { kind: wKind.value, who: wWho.value.split(/[\s,]+/).filter(Boolean), why: wWhy.value }
      : null,
  });

  const snoozeDate = h('input', { type: 'date', value: u.snoozed_until?.slice(0, 10) ?? '' });
  const snoozed = u.snoozed_until || u.snooze_until_change;

  return h('section', { class: 'controls' }, h('h3', null, 'Your state'),
    h('div', { class: 'ctl' }, note, h('div', null, h('button', { onclick: saveNote }, 'Save note'),
      h('span', { class: 'muted' }, ' Ctrl+Enter'))),
    h('label', { class: 'ctl' }, h('input', { type: 'checkbox', checked: !!u.pinned, onchange: (e) => patch({ pinned: e.target.checked }) }), ' Pinned'),
    h('label', { class: 'ctl' }, h('input', { type: 'checkbox', checked: !!u.deep_requested, onchange: (e) => patch({ deep_requested: e.target.checked }) }), ' Request deep pass'),
    h('label', { class: 'ctl' }, 'Class ', cls),
    h('div', { class: 'ctl' }, 'Waiting on ', wKind, ' ', wWho, ' ', wWhy, ' ', h('button', { onclick: saveWaiting }, 'Set')),
    h('div', { class: 'ctl' }, 'Snooze until ', snoozeDate, ' ',
      h('button', { onclick: () => snoozeDate.value && patch({ snoozed_until: snoozeDate.value }) }, 'Snooze'), ' ',
      h('label', null, h('input', { type: 'checkbox', checked: !!u.snooze_until_change, onchange: (e) => patch({ snooze_until_change: e.target.checked }) }), ' until change'), ' ',
      snoozed && h('button', { onclick: () => patch({ snoozed_until: null, snooze_until_change: false }) }, 'Clear snooze')));
}

/** The sections of the expanded area, in order. */
export const SECTIONS = [
  { side: false, render: summary },
  { side: false, render: discussion },
  { side: false, render: findings },
  { side: false, render: related },
  { side: true, render: controls },
  { side: true, render: facts },
  { side: true, render: history },
];

/** Builds the expanded area of a row. */
export function renderDetail(row, ctx) {
  const parts = SECTIONS.map((s) => [s.side, s.render(row, ctx)]).filter(([, n]) => n);
  return h('div', { class: 'detail-body' },
    h('div', { class: 'detail-main' }, parts.filter(([s]) => !s).map(([, n]) => n)),
    h('div', { class: 'detail-side' }, parts.filter(([s]) => s).map(([, n]) => n)));
}
