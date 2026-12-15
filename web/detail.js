// The side column of the discussion tab: the assessment, the user controls, facts and history.
// Assessment text is untrusted model output, so it renders as text, never as markdown.

import { h, shortDate } from './dom.js';
import { LABELS, rowKey, valueLabel, COL, waitStart, waitDays, mergeKey, snoozeThrough, outsideAuthor, flagKeys, duration, costText, effWaiting, plural } from './model.js';
import { CELLS, people, labelPills, plusMinus, closeLink, CLAIM } from './cells.js';

/** A titled section, or null if it has no content. */
function section(title, ...body) {
  const content = body.flat(Infinity).filter((x) => x != null && x !== false && x !== '');
  return content.length ? h('section', null, h('h3', null, title), content) : null;
}

const lead = (label, ...text) => h('p', null, h('b', null, `${label} `), ...text);

function findings(row) {
  const list = row.assessment?.findings ?? [];
  if (!list.length) return null;
  return section('Findings', h('ul', { class: 'findings' }, list.map((f) => h('li', null,
    f.path && h('code', null, f.line != null ? `${f.path}:${f.line}` : f.path), f.path && ' ', f.text))));
}

/**
 * The summary, the waiting state with its reason and wait, and the verdicts with their reasons, the
 * injection quote and the close link.
 */
function assessment(row, ctx) {
  const a = row.assessment;
  const w = effWaiting(row, ctx);
  const days = waitDays(row, ctx);
  const claim = outsideAuthor(row) && h('span', { class: 'muted' }, ` ${CLAIM}`);
  const verdict = (v, label) => v?.verdict && lead(`${label}.`, v.reason, claim);
  return section('Assessment',
    a ? h('p', { class: 'summary' }, a.summary) : h('p', { class: 'muted' }, 'No assessment.'),
    h('p', { class: 'side-waiting' }, h('span', { class: 'muted' }, 'Waiting on '), CELLS.waiting(row, ctx),
      days != null && h('span', { class: 'muted' }, ` for ${days}d`)),
    w?.why && h('p', { class: 'why' }, w.why),
    a && [
      verdict(a.trivial, 'Trivial'),
      verdict(a.serious_fix, 'Serious fix'),
      a.injection?.verdict && lead('Injection?', h('q', null, a.injection.quote)),
      a.close && a.close.kind !== 'none' && a.close.by && lead(a.close.kind === 'duplicate' ? 'Duplicate of' : 'Superseded by',
        closeLink(row, ctx, `#${Number(a.close.by)}`), a.close.reason && ` ${a.close.reason}`),
    ]);
}

function history(row, ctx) {
  const loaded = ctx.history.get(rowKey(row));
  if (!loaded) return section('History', h('button', { class: 'link', onclick: () => ctx.loadHistory(row) }, 'Load assessment history'));
  if (loaded.error) return section('History', h('p', { class: 'bad' }, loaded.error));
  if (!loaded.assessments.length) return section('History', h('p', { class: 'muted' }, 'No assessments.'));
  return section('History', h('ol', { class: 'history' }, loaded.assessments.map((a) => h('li', null,
    h('details', null,
      h('summary', null, [
        shortDate(a.assessed_at), a.model, a.waiting_on && `${a.waiting_on.kind} \u00b7 ${a.waiting_on.need}`,
        ...flagNames(a),
      ].filter(Boolean).join(' · ')),
      a.summary && h('p', null, a.summary),
      findings({ assessment: a }))))));
}

/** The names of the flags of an assessment, for the history. */
const flagNames = (a) => flagKeys({ assessment: a }).map((k) => (k === 'findings' ? `${a.findings.length} findings`
  : k === a.close?.kind ? `${LABELS.flags[k]} #${Number(a.close.by)}` : LABELS.flags[k]));

/** The prompt that starts an adversarial review of a PR in a Claude Code session. */
const reviewPrompt = (row, root) =>
  `Read ${root}/.claude/skills/pr-review/SKILL.md and do the review that it describes for ${row.repo}#${row.number}.`;

/** The facts that help a triage decision. */
function facts(row, ctx) {
  const a = row.assessment;
  const start = waitStart(row, ctx);
  const logins = (xs) => (xs?.length ? people(xs, ctx, row.repo) : null);
  const files = row.conflict_files ?? [];
  const loc = [['source', row.loc?.source], ['test', row.loc?.test], ['generated', row.loc?.generated]]
    .filter(([, x]) => x && (x.add || x.del)).map(([k, x]) => h('span', { class: 'block' }, plusMinus(x), ` ${k}`));
  const omitted = a?.meta?.omitted ?? [];
  const pairs = [
    ['Requested', logins(row.review_requests)],
    ['Approved', logins((row.approvals ?? []).map((x) => x.login))],
    ['Changes req.', logins(row.changes_requested)],
    ['Decision', row.review_decision && valueLabel(COL.approvals, row.review_decision)],
    ['CI', row.ci?.state && row.ci.state !== 'none' && `${row.ci.state}${row.ci.failed ? `, ${row.ci.failed} failed` : ''}`],
    ['Merge', valueLabel(COL.mergeable, mergeKey(row))],
    ['Conflicts', files.length ? h('span', null, files.map((f) => h('code', { class: 'block' }, f))) : null],
    ['Lines', loc.length ? [loc, row.files_changed != null && h('span', { class: 'block muted' }, plural(row.files_changed, 'file'))] : null],
    ['Labels', row.labels?.length ? labelPills(row) : null],
    ['Opened', shortDate(row.created_at)],
    ['Wait since', start && `${shortDate(start.since)} (${LABELS.waitRule[start.rule] ?? start.rule ?? ''})`],
    ['Closed', shortDate(row.closed_at)],
    ['Stale', row.stale && row.stale !== 'fresh' && valueLabel(COL.stale, row.stale)],
    ['Assessed', a && [shortDate(a.assessed_at), a.model, a.meta?.duration_ms != null && duration(a.meta.duration_ms / 1000),
      a.meta?.cost_usd != null && costText(a.meta.cost_usd)].filter(Boolean).join(' · ')],
    ['Not read', a?.meta && (a.meta.diff_error ? a.meta.diff_error
      : omitted.length ? h('span', { title: omitted.map((o) => `${o.path} (${o.class}, +${o.add} \u2212${o.del}, ${o.why})`).join('\n') },
        `${plural(omitted.length, 'file')} of the diff`) : null)],
    ['Assessed head', a?.head_sha && a.head_sha !== row.head_sha && h('code', { title: a.head_sha }, a.head_sha.slice(0, 10))],
  ].filter(([, v]) => v != null && v !== '' && v !== false);
  return section('Facts', h('dl', { class: 'facts' }, pairs.map(([k, v]) => [h('dt', null, k), h('dd', null, v)])));
}

const WAITING_KINDS = ['maintainer', 'author', 'external', 'nobody'];

/**
 * Controls for the user state. Each control sends a `PATCH` of its own fields. Text fields have a
 * `name`, and an edit marks them `data-dirty`, so the panel can keep unsaved text when it rebuilds the column.
 */
function controls(row, ctx) {
  const u = row.user ?? {};
  const a = row.assessment;
  const patch = (body) => ctx.patch(row, body, true);

  const note = h('textarea', { name: 'note', rows: 2, placeholder: 'Note (Ctrl+Enter saves)', 'aria-label': 'Note', value: u.note ?? '' });
  const saveNote = () => note.value !== (u.note ?? '') && patch({ note: note.value });
  note.addEventListener('keydown', (e) => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) saveNote(); });
  note.addEventListener('change', saveNote);

  const ow = u.override_waiting_on;
  const wKind = h('select', { name: 'kind', 'aria-label': 'Waiting on override' }, h('option', { value: '', selected: !ow }, `LLM: ${a?.waiting_on?.kind ?? 'none'}`),
    WAITING_KINDS.map((k) => h('option', { value: k, selected: ow?.kind === k }, k)));
  const wWho = h('input', { type: 'text', name: 'who', placeholder: 'logins', 'aria-label': 'Waiting on logins', value: (ow?.who ?? []).join(', ') });
  const wWhy = h('input', { type: 'text', name: 'why', placeholder: 'why', 'aria-label': 'Waiting reason', value: ow?.why ?? '' });
  const saveWaiting = () => patch({
    override_waiting_on: wKind.value
      ? { kind: wKind.value, who: wWho.value.split(/[\s,]+/).filter(Boolean), why: wWhy.value }
      : null,
  });

  const snoozeDate = h('input', { type: 'date', name: 'snooze', 'aria-label': 'Snooze through this date', title: 'Hidden through this date', value: u.snoozed_until?.slice(0, 10) ?? '' });
  const copy = h('button', {
    title: 'Copies a prompt for a Claude Code session.',
    onclick: async () => {
      copy.textContent = await navigator.clipboard.writeText(reviewPrompt(row, ctx.root)).then(() => 'Copied', () => 'Copy failed');
      setTimeout(() => { copy.textContent = 'Copy review prompt'; }, 2000);
    },
  }, 'Copy review prompt');
  const check = (field, label) => h('label', null,
    h('input', { type: 'checkbox', checked: !!u[field], onchange: (e) => patch({ [field]: e.target.checked }) }), ` ${label}`);

  return h('section', { class: 'controls', oninput: (e) => { e.target.dataset.dirty = ''; } },
    h('h3', null, 'Your state ', h('span', { class: 'saved', hidden: true }, 'saved')),
    h('div', { class: 'ctl-note' }, note, h('button', { onclick: saveNote }, 'Save')),
    h('div', { class: 'ctl-grid' },
      h('span', null, 'Waiting'), h('div', null, wKind, wWho, wWhy, h('button', { onclick: saveWaiting }, 'Set')),
      h('span', null, 'Snooze'), h('div', null, snoozeDate,
        h('button', { onclick: () => snoozeDate.value && patch({ snoozed_until: snoozeDate.value }) }, 'Snooze'),
        ...[['Tomorrow', 1], ['Next Monday', 'monday'], ['One week', 7]].map(([label, days]) =>
          h('button', { onclick: () => patch({ snoozed_until: snoozeThrough(Date.now(), days) }) }, label)),
        check('snooze_until_change', 'until change'),
        (u.snoozed_until || u.snooze_until_change) && h('button', { onclick: () => patch({ snoozed_until: null, snooze_until_change: false }) }, 'Clear')),
      h('span', null, ''), h('div', null, check('pinned', 'Pinned'), copy,
        row.state === 'open' && h('button', { title: 'Run the triage pass on this PR now', onclick: () => ctx.assess(row) }, 'Assess again'))));
}

/** Builds the side column of the discussion tab for a row. */
export function renderSide(row, ctx) {
  return h('aside', { class: 'side' }, [assessment, findings, controls, facts, history].map((f) => f(row, ctx)));
}

/** Copies the unsaved text of the named fields of an old side column to its rebuilt one. */
export function keepEdits(from, to) {
  for (const el of from.querySelectorAll('[name][data-dirty]')) {
    const t = to.querySelector(`[name="${el.name}"]`);
    if (!t) continue;
    t.value = el.value;
    t.dataset.dirty = '';
  }
}
