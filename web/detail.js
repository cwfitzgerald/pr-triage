// The expanded area of a row: next action, findings, assessment text, related PRs, facts, history and user controls.

import { h, extLink, markdown, shortDate } from './dom.js';
import { LABELS, rowKey, valueLabel, COL, mergeKey } from './model.js';
import { people, labelPills } from './cells.js';

/** A titled section, or null if it has no content. */
function section(title, ...body) {
  const content = body.flat(Infinity).filter((x) => x != null && x !== false && x !== '');
  return content.length ? h('section', null, h('h3', null, title), content) : null;
}

const lead = (label, ...text) => h('p', null, h('b', null, `${label} `), ...text);

function nextAction(row) {
  const a = row.assessment;
  if (!a) return h('section', { class: 'next' }, h('p', { class: 'muted' }, 'No assessment.'));
  return h('section', { class: 'next' },
    a.next_action && h('p', { class: 'next-action' }, a.next_action),
    a.waiting_on?.why && lead('Waiting:', a.waiting_on.why));
}

function findings(row) {
  const list = row.assessment?.findings ?? [];
  if (!list.length) return null;
  return section('Findings', h('ul', { class: 'findings' }, list.map((f) => h('li', null,
    h('span', { class: `chip sev-${f.severity}` }, f.severity ?? ''),
    h('div', null,
      f.path && h('code', null, f.line != null ? `${f.path}:${f.line}` : f.path), f.path && ' ',
      markdown(f.text, true),
      f.basis && f.basis !== 'code' && h('span', { class: 'muted' }, ` (${f.basis})`))))));
}

function summary(row) {
  const s = row.assessment?.summary;
  return s ? section('Summary', h('p', null, s)) : null;
}

function discussion(row) {
  const d = row.assessment?.discussion;
  if (!d) return null;
  // The app removes the clamp and the button when the text fits.
  const body = markdown(d);
  body.classList.add('discussion', 'clamped');
  const more = h('button', { class: 'link more' }, 'Show more');
  more.addEventListener('click', () => {
    more.textContent = body.classList.toggle('clamped') ? 'Show more' : 'Show less';
  });
  return section('Discussion', body, more);
}

function related(row, ctx) {
  const list = row.assessment?.related ?? [];
  if (!list.length) return null;
  return section('Related', h('ul', { class: 'related' }, list.map((rel) => {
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

function history(row, ctx) {
  const loaded = ctx.history.get(rowKey(row));
  if (!loaded) return section('History', h('button', { class: 'link', onclick: () => ctx.loadHistory(row) }, 'Load assessment history'));
  if (loaded.error) return section('History', h('p', { class: 'bad' }, loaded.error));
  if (!loaded.assessments.length) return section('History', h('p', { class: 'muted' }, 'No assessments.'));
  return section('History', h('ol', { class: 'history' }, loaded.assessments.map((a) => h('li', null,
    h('details', null,
      h('summary', null, [
        shortDate(a.assessed_at), a.depth, LABELS.classification[a.classification] ?? a.classification,
        a.waiting_on && `waiting on ${a.waiting_on.kind}${a.waiting_on.who?.length ? ` (${a.waiting_on.who.join(', ')})` : ''}`,
        a.model, a.imported && 'imported',
      ].filter(Boolean).join(' · ')),
      a.next_action && lead('Next action:', a.next_action),
      a.summary && h('p', null, a.summary),
      a.discussion && markdown(a.discussion))))));
}

/** Facts with no visible column. `col` names the column that already shows a fact. */
function facts(row, ctx) {
  const a = row.assessment;
  const shown = new Set(ctx.cols());
  const logins = (xs) => (xs?.length ? people(xs, ctx, row.repo) : null);
  const pm = (x) => (x && (x.add || x.del) ? `+${x.add ?? 0} −${x.del ?? 0}` : null);
  const files = row.conflict_files ?? [];
  const pairs = [
    ['Labels', labelPills(row), 'labels'],
    ['Requested', logins(row.review_requests)],
    ['Approved', logins((row.approvals ?? []).map((x) => x.login)), 'approvals'],
    ['Changes req.', logins(row.changes_requested), 'approvals'],
    ['Decision', row.review_decision && valueLabel(COL.approvals, row.review_decision), 'approvals'],
    ['Source', pm(row.loc?.source), 'loc'],
    ['Test', pm(row.loc?.test), 'tloc'],
    ['Generated', pm(row.loc?.generated)],
    ['Files', row.files_changed],
    ['Base', row.base_ref],
    ['Merge', valueLabel(COL.mergeable, mergeKey(row)), 'mergeable'],
    ['Conflicts', files.length ? h('span', null, files.map((f) => h('code', { class: 'block' }, f))) : null],
    ['Wait since', row.wait_since && `${shortDate(row.wait_since)} (${row.wait_rule ?? ''})`],
    ['GitHub waits on', row.mech_waiting],
    ['CI', row.ci?.state && row.ci.state !== 'none' && `${row.ci.state}${row.ci.failed ? `, ${row.ci.failed} failed` : ''}`, 'ci'],
    ['Agent', row.agent_disclosure, 'agent'],
    ['Opened', shortDate(row.created_at), 'opened'],
    ['Activity', shortDate(row.last_human_activity_at)],
    ['Closed', shortDate(row.closed_at), 'closed'],
    ['Head', row.head_sha && h('code', { title: row.head_sha }, row.head_sha.slice(0, 10))],
    ['Stale', row.stale && row.stale !== 'fresh' && valueLabel(COL.stale, row.stale), 'stale'],
    ['Assessed', a && [shortDate(a.assessed_at), a.depth, a.model, a.imported && 'imported'].filter(Boolean).join(' · ')],
    ['Assessed head', a?.head_sha && a.head_sha !== row.head_sha && h('code', { title: a.head_sha }, a.head_sha.slice(0, 10))],
  ].filter(([, v, col]) => v != null && v !== '' && v !== false && !(col && shown.has(col)));
  return section('Facts', h('dl', { class: 'facts' }, pairs.map(([k, v]) => [h('dt', null, k), h('dd', null, v)])));
}

const WAITING_KINDS = ['maintainer', 'author', 'ci', 'external', 'nobody'];

/** Controls for the user state. Each control sends a `PATCH` of its own fields. */
function controls(row, ctx) {
  const u = row.user ?? {};
  const a = row.assessment;
  const patch = (body) => ctx.patch(row, body);

  const note = h('textarea', { rows: 2, placeholder: 'Note (Ctrl+Enter saves)', value: u.note ?? '' });
  const saveNote = () => patch({ note: note.value });
  note.addEventListener('keydown', (e) => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) saveNote(); });

  const aClass = a ? LABELS.classification[a.classification] ?? a.classification : 'none';
  const cls = h('select', { onchange: () => patch({ override_classification: cls.value || null }) },
    h('option', { value: '', selected: u.override_classification == null }, `LLM: ${aClass}`),
    Object.entries(LABELS.classification).map(([v, label]) => h('option', { value: v, selected: v === u.override_classification }, label)));

  const ow = u.override_waiting_on;
  const wKind = h('select', null, h('option', { value: '', selected: !ow }, `LLM: ${a?.waiting_on?.kind ?? 'none'}`),
    WAITING_KINDS.map((k) => h('option', { value: k, selected: ow?.kind === k }, k)));
  const wWho = h('input', { type: 'text', placeholder: 'logins', value: (ow?.who ?? []).join(', ') });
  const wWhy = h('input', { type: 'text', placeholder: 'why', value: ow?.why ?? '' });
  const saveWaiting = () => patch({
    override_waiting_on: wKind.value
      ? { kind: wKind.value, who: wWho.value.split(/[\s,]+/).filter(Boolean), why: wWhy.value }
      : null,
  });

  const snoozeDate = h('input', { type: 'date', value: u.snoozed_until?.slice(0, 10) ?? '' });
  const check = (field, label) => h('label', null,
    h('input', { type: 'checkbox', checked: !!u[field], onchange: (e) => patch({ [field]: e.target.checked }) }), ` ${label}`);

  return h('section', { class: 'controls' }, h('h3', null, 'Your state'),
    h('div', { class: 'ctl-note' }, note, h('button', { onclick: saveNote }, 'Save')),
    h('div', { class: 'ctl-grid' },
      h('span', null, 'Work left'), h('div', null, cls),
      h('span', null, 'Waiting'), h('div', null, wKind, wWho, wWhy, h('button', { onclick: saveWaiting }, 'Set')),
      h('span', null, 'Snooze'), h('div', null, snoozeDate,
        h('button', { onclick: () => snoozeDate.value && patch({ snoozed_until: snoozeDate.value }) }, 'Snooze'),
        check('snooze_until_change', 'until change'),
        (u.snoozed_until || u.snooze_until_change) && h('button', { onclick: () => patch({ snoozed_until: null, snooze_until_change: false }) }, 'Clear')),
      h('span', null, ''), h('div', null, check('pinned', 'Pinned'), check('deep_requested', 'Request deep pass'))));
}

/** The sections of the expanded area, in order, for the main and the side column. */
const MAIN = [nextAction, findings, summary, discussion, related];
const SIDE = [facts, controls, history];

/** Builds the expanded area of a row. */
export function renderDetail(row, ctx) {
  return h('div', { class: 'detail-body' },
    h('div', { class: 'detail-main' }, MAIN.map((f) => f(row, ctx))),
    h('div', { class: 'detail-side' }, SIDE.map((f) => f(row, ctx))));
}
