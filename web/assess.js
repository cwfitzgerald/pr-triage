// The Assess card: the candidates of a triage pass before it starts, the state of each PR while it runs, and the report of the last pass.

import { h, age, stamp, placeBox } from './dom.js';
import { LABELS, rowKey, assessCandidate, assessEta, assessItems, tokenText, costText, duration, plural } from './model.js';

const $ = (id) => document.getElementById(id);
const WIDTH = 440;
const STALE = ['new', 'code', 'conversation'];
/** The age of the last sync, in seconds, from which the card shows it as a warning. */
const OLD_SYNC = 3600;
const PHASES = { fetch: 'Fetching the PR heads', read: 'Reading the conversations', assess: 'Running the model' };

const card = h('div', { id: 'assess-card', class: 'sync-card assess-card', popover: 'auto', role: 'dialog', 'aria-label': 'Triage pass' });
document.body.append(card);
/** The kinds of staleness that the next pass takes. */
const chosen = new Set(STALE);
/** The row keys of the candidates that the user unticked. The next pass leaves them out. */
const left = new Set();
/** The candidates of the chosen kinds, as the card shows them. */
let picked = [];
/** The last `/api/meta` response, and the rows by key. */
let meta = null;
let byKey = new Map();
/** `{start, stop, reveal, onOpen}` from the app. */
let hooks = null;

const facts = h('dl', { class: 'facts' });
const counts = Object.fromEntries(STALE.map((k) => [k, h('span', { class: 'muted' })]));
const toggles = h('div', { class: 'assess-toggles' }, STALE.map((k) => h('label', { class: 'toggle' },
  h('input', { type: 'checkbox', checked: true, onchange: (e) => { (e.target.checked ? chosen.add(k) : chosen.delete(k)); draw(); } }),
  ` ${LABELS.stale[k]} `, counts[k])));
const start = h('button', { onclick: () => hooks.start({
  stale: STALE.filter((k) => chosen.has(k)),
  exclude: picked.filter((r) => left.has(rowKey(r))).map((r) => ({ slug: r.repo, number: r.number })),
}) });
/** Ticks or unticks all candidates of the chosen kinds. */
const tickAll = (on) => {
  for (const r of picked) on ? left.delete(rowKey(r)) : left.add(rowKey(r));
  draw();
};
const ticks = h('span', null, h('button', { onclick: () => tickAll(true) }, 'All'), ' ', h('button', { onclick: () => tickAll(false) }, 'None'));
const stop = h('button', { onclick: () => hooks.stop() }, 'Stop');
const list = h('ul', { class: 'assess-list' });
const report = h('div', { class: 'assess-report' });
card.append(facts, h('div', { class: 'assess-controls' }, toggles, ticks, start, stop), list, report);

export const assessCardOpen = () => card.matches(':popover-open');

/** Shows `m`, a `/api/meta` response, and the candidates of `rows`, a map by row key, in the card if it is open. */
export function renderAssessCard(m, rows) {
  meta = m;
  byKey = rows;
  draw();
}

const fact = (term, ...value) => [h('dt', null, term), h('dd', null, ...value)];
const bad = (text) => h('span', { class: 'bad sync-error' }, text);

/** Replaces the children of `el` with those of `next` if the text differs, so that a text selection or focus stays. */
function swap(el, next) {
  if (next.textContent !== el.textContent) el.replaceChildren(...next.childNodes);
}

/**
 * Shows `lines` in the list `el`. If the PRs are the same, it changes only their states and
 * checkboxes, so that focus stays while the running times change.
 */
function swapList(el, lines) {
  // The candidate list and the run list share `el`; only the first has checkboxes.
  const same = lines.length === el.children.length
    && lines.every((l, i) => el.children[i].dataset.key === l.dataset.key && el.children[i].childElementCount === l.childElementCount);
  if (!same) return el.replaceChildren(...lines);
  lines.forEach((l, i) => {
    const old = el.children[i];
    old.lastChild.replaceWith(l.lastChild);
    const box = old.querySelector('input');
    if (box) box.checked = l.querySelector('input').checked;
  });
}

/** A line of the list: a checkbox if `box`, the PR, which opens its row, and a state. */
function line(key, state, cls, box = false) {
  const name = meta.repos.length > 1 ? key : `#${key.split('#')[1]}`;
  return h('li', { 'data-key': key },
    box && h('input', { type: 'checkbox', checked: !left.has(key), 'aria-label': `Assess ${name}`,
      onchange: (e) => { (e.target.checked ? left.delete(key) : left.add(key)); draw(); } }),
    h('button', { onclick: () => hooks.reveal(key) }, name),
    h('span', { class: 'assess-title' }, byKey.get(key)?.title ?? ''),
    h('span', { class: cls ?? 'muted', title: state }, state));
}

function draw() {
  if (!assessCardOpen() || !meta) return;
  const now = Date.now();
  const since = (iso) => duration((now - Date.parse(iso)) / 1000);
  const run = meta.assess;
  const s = meta.assess_settings;
  toggles.hidden = ticks.hidden = start.hidden = !!run;
  stop.hidden = !run;
  if (run) {
    const eta = assessEta(run, now);
    swap(facts, h('dl', null,
      fact('Phase', PHASES[run.phase] ?? 'Starting'),
      fact('Done', [`${run.done} / ${run.total ?? '?'}`, run.failed && `${run.failed} failed`, run.skipped && `${run.skipped} skipped`].filter(Boolean).join(', ')),
      fact('Elapsed', since(run.started_at)),
      eta > 0 && fact('Left', `about ${duration(eta)}`),
      fact('Tokens', tokenText(run.usage)),
      run.cost_usd > 0 && fact('Cost', costText(run.cost_usd))));
    swapList(list, assessItems(run).map((i) => {
      const state = i.state === 'running' ? `running ${since(i.started_at)}`
        : i.state === 'failed' ? `failed: ${i.reason}`
        : i.state === 'skipped' ? 'skipped: changed since sync'
        : i.state === 'done' ? `done in ${duration((Date.parse(i.finished_at) - Date.parse(i.started_at)) / 1000)}` : 'queued';
      return line(rowKey(i), state, i.state === 'failed' ? 'bad' : i.state === 'running' ? null : 'muted');
    }));
    report.replaceChildren();
    return;
  }
  const candidates = [...byKey.values()].filter(assessCandidate);
  for (const k of STALE) counts[k].textContent = candidates.filter((r) => r.stale === k).length;
  picked = candidates.filter((r) => chosen.has(r.stale));
  const ticked = picked.filter((r) => !left.has(rowKey(r))).length;
  start.textContent = `Start ${ticked}`;
  start.disabled = ticked === 0;
  const synced = meta.repos.some((r) => !r.last_sync_at) ? null : meta.repos.map((r) => r.last_sync_at).sort()[0];
  const old = !synced || (now - Date.parse(synced)) / 1000 > OLD_SYNC;
  swap(facts, h('dl', null,
    s && fact('Model', `${s.model} · effort ${s.effort} · ${s.processes} at a time`),
    fact('Last sync', h('span', { class: old ? 'bad' : null }, synced ? `${age(synced, now)} ago` : 'never',
      old && '. A pass skips the PRs that changed since sync; sync first.'))));
  swapList(list, picked.map((r) => line(rowKey(r), LABELS.stale[r.stale], null, true)));
  const last = meta.last_assess;
  if (!last) {
    report.replaceChildren();
    return;
  }
  const took = last.finished_at && duration((Date.parse(last.finished_at) - Date.parse(last.started_at)) / 1000);
  const failures = (last.failed ?? []).map((f) => line(`${f.repo}#${f.number}`, f.reason, 'bad'));
  const skipped = (last.skipped ?? []).map((f) => line(`${f.repo}#${f.number}`, 'changed since sync'));
  const flagged = (last.flags ?? []).map((f) => line(`${f.repo}#${f.number}`, f.flags.join(', ')));
  swap(report, h('div', null,
    h('dl', { class: 'facts' },
      h('dt', { class: 'sync-repo' }, 'Last pass'),
      last.started_at && fact('Started', `${stamp(last.started_at)} (${age(last.started_at, now)} ago)`),
      took && fact('Took', took),
      last.error ? fact('Error', bad(last.error))
        : fact('Result', `${last.assessed} assessed, ${last.failed.length} failed, ${skipped.length} skipped, ${last.retried} retried`),
      last.stopped && fact('Stopped', bad(last.stopped)),
      last.usage && fact('Tokens', tokenText(last.usage)),
      last.cost_usd > 0 && fact('Cost', costText(last.cost_usd))),
    failures.length > 0 && [h('div', { class: 'muted' }, plural(failures.length, 'failure')), h('ul', { class: 'assess-list' }, failures)],
    skipped.length > 0 && [h('div', { class: 'muted' }, `Skipped ${plural(skipped.length, 'PR')}: sync, then assess again`), h('ul', { class: 'assess-list' }, skipped)],
    flagged.length > 0 && [h('div', { class: 'muted' }, `New flags on ${plural(flagged.length, 'PR')}`), h('ul', { class: 'assess-list' }, flagged)]));
}

/** Puts the card below the button, inside the window. */
const place = () => placeBox(card, $('assess'), { width: WIDTH, align: 'left', need: 0 });

/**
 * The Assess button opens and closes the card. A click outside it or Escape closes it.
 * `start(body)` starts a pass, `stop()` stops it, `reveal(key)` shows a row, and `onOpen()` runs each time the card opens.
 */
export function wireAssess(callbacks) {
  hooks = callbacks;
  $('assess').popoverTargetElement = card;
  card.addEventListener('toggle', (e) => {
    if (e.newState !== 'open') return;
    place();
    draw();
    hooks.onOpen();
  });
  window.addEventListener('resize', () => assessCardOpen() && place());
}
