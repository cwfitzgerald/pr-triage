// The review dialog for one PR: a discussion tab and a diff tab.

import { h, extLink } from './dom.js';
import { rowKey } from './model.js';
import { closeAssign } from './assign.js';
import { assigneesButton } from './cells.js';
import { diffTab } from './diff.js';
import { renderDiscussion, readerState, restoreScroll, editButton, freshness } from './discussion.js';
import { makeReview, reviewButtons, closePanelBox } from './review.js';
import { renderSide, keepEdits } from './detail.js';

const TABS = [{ id: 'discussion', label: 'Discussion' }, { id: 'diff', label: 'Diff' }];
const panel = document.getElementById('panel');
panel.addEventListener('cancel', (event) => {
  event.preventDefault();
  escapePanel();
});
/**
 * The open PR as `{row, bodies, buttons, load, rv, title, titleEdit, side, sideScroll}`. `bodies`
 * holds the element of each tab, `load` names the newest read of the diff, `rv` is the review state,
 * `title` and `titleEdit` are the title in the header and its Edit button, `side` is the side column
 * of the discussion tab, and `sideScroll` its scroll while the tab hides. The diff tab adds the
 * commit that it shows (see `diffTab`).
 */
let current = null;
/** The tab that shows. */
let tab = TABS[0].id;

/** The key of the row whose panel is open, or null. */
export const panelKey = () => current && rowKey(current.row);

/** Opens the adjacent PR in the current table order. */
export function stepPanel(delta) {
  if (!current) return;
  const { row, rv } = current;
  const next = rv.ctx.adjacent(row, delta);
  if (!next) return rv.ctx.flash(delta < 0 ? 'First PR in this view.' : 'Last PR in this view.');
  rv.ctx.openPanel(next, tab);
  document.querySelector('tr.paneled')?.scrollIntoView({ block: 'nearest' });
}

function mark(on) {
  document.querySelector(`tr.row[data-key="${CSS.escape(panelKey())}"]`)?.classList.toggle('paneled', on);
}

/** Closes the boxes over the panel: the composer, the thread box and the Review or Approve box. */
function closeBoxes() {
  closeAssign();
  closePanelBox();
  return current?.rv.closeBoxes?.() ?? false;
}

export function closePanel() {
  if (!current) return;
  closeBoxes();
  const row = document.querySelector('tr.paneled');
  mark(false);
  current = null;
  panel.close();
  panel.replaceChildren();
  row?.focus({ preventScroll: true });
}

/** Closes the top layer of the panel at Escape: an open composer, else the panel. */
export function escapePanel() {
  if (!current?.rv.closeBoxes?.()) closePanel();
}

/** Opens the panel of the row at a tab. A second call for the same row and tab closes it. */
export function openPanel(row, ctx, id) {
  const showAgent = id === 'agent';
  if (showAgent) id = 'diff';
  if (panelKey() === rowKey(row)) {
    if (id === tab) closePanel();
    else select(id);
    return;
  }
  // Each PR starts with empty tab bodies.
  if (current) {
    closeBoxes();
    mark(false);
  }
  const side = renderSide(row, ctx);
  const loading = () => [h('p', { class: 'muted pad' }, 'Loading.')];
  const bodies = new Map(TABS.map((t) => [t.id, h('div', { class: `panel-body tab-${t.id}` },
    t.id === 'discussion' ? h('div', { class: 'disc-wrap' }, h('div', { class: 'disc' }, loading()), side) : loading())]));
  const buttons = new Map(TABS.map((t) => [t.id, h('button', { role: 'tab', onclick: () => select(t.id) }, t.label)]));
  // A write that ends after the panel shows another PR changes nothing in the panel.
  const rv = makeReview(row, ctx, (data) => current?.rv === rv && showDiscussion(data));
  const title = h('div', { id: 'pr-title', class: 'panel-title' });
  showTitle(title, row);
  // The discussion tells if the user can edit the PR.
  const titleEdit = editButton(rv, 'title', 'Edit the title', () => rv.row.title, title,
    (text, base) => rv.post('title', { base, title: text.replaceAll('\n', ' ').trim() }), { rows: 1, line: true, placeholder: 'Title' });
  titleEdit.hidden = true;
  const mine = current = { row, bodies, buttons, rv, title, titleEdit, showAgent, side };
  rv.reread = () => readDiscussion(mine, true);
  rv.showDiff = () => { if (current === mine && tab !== 'diff') select('diff'); };
  rv.showDiscussion = () => { if (current === mine && tab !== 'discussion') select('discussion'); };
  rv.onDrafts = () => current === mine && rv.data && showDiscussion(rv.data);
  rv.openDraft = (key, target) => {
    if (rv.row.state !== 'open') return ctx.flash(`#${row.number} is ${rv.row.state}: it takes no new review comments.`);
    select('diff');
    if (!rv.compose) ctx.flash('The diff is not read yet.');
    else if (!rv.compose(key, target)) ctx.flash('The diff does not show the lines of this draft.');
  };
  mark(true);
  panel.replaceChildren(
    h('header', { class: 'panel-head' },
      h('div', { class: 'panel-top' },
        title, titleEdit,
        ...[-1, 1].map((delta) => h('button', {
          title: delta < 0 ? 'Previous PR (k)' : 'Next PR (j)',
          onclick: () => stepPanel(delta),
        }, delta < 0 ? '↑' : '↓')),
        extLink(row.url, h('span', { class: 'icon icon-github', title: 'Open on GitHub', role: 'img', 'aria-label': 'Open on GitHub' })),
        h('button', { title: 'Read the facts, the diff and the discussion again', onclick: () => reload(mine, ctx) }, '↻'),
        sizeButton(),
        h('button', { title: 'Close (Esc)', 'aria-label': 'Close review dialog', onclick: closePanel }, '✕')),
      h('div', { id: 'panel-status', role: 'status' }),
      h('div', { class: 'panel-bar' },
        h('span', { class: 'tabs', role: 'tablist' }, [...buttons.values()]),
        assignees(row, ctx),
        h('span', { class: 'spacer' }),
        reviewButtons(rv))),
    ...bodies.values());
  if (!panel.open) panel.showModal();
  select(id);
  buttons.get(id).focus({ preventScroll: true });
  // The tabs show drafts, so they read after the drafts.
  rv.loaded.then(() => {
    if (current !== mine) return;
    titleEdit.restore();
    load(false);
  });
  ctx.refresh(row, true);
}

/** Refreshes the PR of `mine`, then reads both tabs again, except a tab that the new row read already. */
async function reload(mine, ctx) {
  const before = mine.row;
  const next = await ctx.refresh(before);
  const read = next ? changed(before, next) : {};
  if (current === mine) load(true, { diff: !read.diff, discussion: !read.discussion });
}

/**
 * The tabs that a new version `b` of the row `a` makes old: the diff for a new head, base branch or
 * state (only an open PR takes comments), and the discussion for a new `updated_at`.
 */
const changed = (a, b) => ({
  diff: a.head_sha !== b.head_sha || a.base_ref !== b.base_ref || a.base_sha !== b.base_sha || a.state !== b.state,
  discussion: a.updated_at !== b.updated_at,
});

/** Shows the number and the title of the row in the header element `el`. */
function showTitle(el, row) {
  el.title = `#${row.number} ${row.title}`;
  el.replaceChildren(extLink(row.url, h('span', { class: 'muted' }, `#${row.number} `), row.title));
}

const assignees = (row, ctx) => assigneesButton(row, ctx, 'nobody', 'Assigned');

/**
 * Shows a new version of the row in the panel header and the side column, if the panel is open for
 * that PR, and reads again each tab that it makes old (see `changed`). The side column is rebuilt
 * only for a row that differs, or with `force`.
 */
export function updatePanel(row, ctx, force = false) {
  if (panelKey() !== rowKey(row)) return;
  const read = changed(current.row, row);
  const same = !force && JSON.stringify(current.row) === JSON.stringify(row);
  current.row = current.rv.row = row;
  showTitle(current.title, row);
  panel.querySelector('.panel-assignees').replaceWith(assignees(row, ctx));
  current.rv.refresh();
  if (current.rv.data) panel.querySelector('.disc-age')?.replaceWith(freshness(current.rv.data, current.rv));
  if (!same) replaceSide(renderSide(row, ctx));
  const mine = current;
  mine.rv.loaded.then(() => current === mine && load(false, read));
}

/** The names of the fields of the side column that each user state field comes from. */
const SIDE_FIELDS = { note: ['note'], override_waiting_on: ['kind', 'who', 'why'], snoozed_until: ['snooze'] };

/**
 * Takes the marks of unsaved text off the fields that the user state `body` saved for the PR `key`,
 * so that they show the value of the server. A note that changed since the send keeps its mark.
 */
export function sideSaved(key, body) {
  if (panelKey() !== key) return;
  for (const name of Object.keys(body).flatMap((k) => SIDE_FIELDS[k] ?? [])) {
    const el = current.side.querySelector(`[name="${name}"]`);
    if (el && (name !== 'note' || el.value === body.note)) delete el.dataset.dirty;
  }
}

/** Shows `saved` in the side column for a moment, if the panel shows the PR `key`. */
export function showSaved(key) {
  const saved = panelKey() === key && current.side.querySelector('.saved');
  if (!saved) return;
  saved.hidden = false;
  setTimeout(() => { saved.hidden = true; }, 2000);
}

/** A body of the tab `id` with the nodes. */
const tabBody = (id, nodes) => h('div', { class: `panel-body tab-${id}`, hidden: tab !== id }, nodes);

/**
 * Puts the bar and the list of `renderDiscussion`, or a message in place of the list, into the
 * discussion tab `body`. The side column stays as it is.
 */
function setDiscussion(body, nodes) {
  const [bar, list] = nodes[0]?.classList?.contains('dbar') ? nodes : [null, h('div', { class: 'disc' }, nodes)];
  body.querySelector(':scope > .dbar')?.remove();
  if (bar) body.prepend(bar);
  body.querySelector('.disc').replaceWith(list);
}

/**
 * Puts a new side column in place of the current one. It keeps unsaved text, the scroll, and the
 * focus: on the field of the same name, else on the control at the same place.
 */
function replaceSide(side) {
  const old = current.side;
  keepEdits(old, side);
  const focused = old.contains(document.activeElement) ? document.activeElement : null;
  const controls = (el) => [...el.querySelectorAll('a, button, input, select, textarea, summary')];
  const at = controls(old).indexOf(focused);
  const scroll = old.checkVisibility() ? old.scrollTop : current.sideScroll ?? 0;
  old.replaceWith(side);
  side.scrollTop = scroll;
  current.side = side;
  if (!focused) return;
  const next = (focused.name && side.querySelector(`[name="${CSS.escape(focused.name)}"]`)) || controls(side)[at];
  next?.focus({ preventScroll: true });
  if (next?.tagName === 'TEXTAREA') next.setSelectionRange(focused.selectionStart, focused.selectionEnd);
}

/**
 * Shows a discussion response in the discussion tab, the diff threads and the header. The reader
 * keeps the open cards and the place in the list.
 */
function showDiscussion(data) {
  const { rv, bodies } = current;
  rv.data = data;
  rv.refresh();
  current.titleEdit.hidden = data.body == null;
  const body = bodies.get('discussion');
  const state = readerState(body);
  setDiscussion(body, renderDiscussion(data, rv, state));
  body.reader = state;
  // The AI cards fill before the scroll returns, because the scroll can follow one of them.
  rv.agent?.refreshComments?.();
  restoreScroll(body, state);
  rv.onThreads?.(data);
}

/** Reads the JSON response of a GET; throws the error text of the server. */
async function getJson(path) {
  const res = await fetch(path);
  const data = await res.json();
  if (!res.ok) throw new Error(data.error ?? res.statusText);
  return data;
}

/** The nodes of a failed read, with a button that reads both tabs again. */
const failed = (e) => [h('p', { class: 'bad pad' }, `${e.message} `, h('button', { onclick: () => load(false) }, 'Try again'))];

/**
 * Reads the discussion of the open PR `mine`. `fresh` makes the server read it from GitHub. The tab
 * shows a failure if it has no discussion; else the toolbar shows it. Returns a promise of the end.
 */
function readDiscussion(mine, fresh) {
  const { row, rv, bodies } = mine;
  const apply = rv.begin(true);
  return getJson(`api/discussion/${row.repo}/${row.number}${fresh ? '?fresh=1' : ''}`).then(apply, (e) => {
    if (current !== mine) return;
    const body = bodies.get('discussion');
    if (rv.data) {
      body.querySelector('.disc').classList.remove('loading');
      return rv.ctx.flash(e.message);
    }
    setDiscussion(body, failed(e));
  });
}

function select(id) {
  const was = current.bodies.get(tab);
  if (tab !== id && !was.hidden) {
    // A hidden tab has no layout, so the reader state and the scroll of the side column are kept when it hides.
    was.reader = readerState(was);
    if (tab === 'discussion') current.sideScroll = current.side.scrollTop;
    current.rv.closeBoxes?.();
  }
  tab = id;
  for (const [k, b] of current.buttons) b.setAttribute('aria-selected', String(k === id));
  for (const [k, body] of current.bodies) body.hidden = k !== id;
  restoreScroll(current.bodies.get(id), current.bodies.get(id).reader);
  if (id === 'discussion') current.side.scrollTop = current.sideScroll ?? 0;
}

/**
 * Reads the tabs that `tabs` names (by default both) and then replaces their bodies. `fresh` makes
 * the server build the responses again.
 */
function load(fresh, tabs = { diff: true, discussion: true }) {
  const mine = current;
  const { row, bodies, rv } = mine;
  // The side column of the discussion stays usable while the list reads again.
  for (const [id, body] of bodies) if (tabs[id] && body.querySelector('.dbar')) (id === 'discussion' ? body.querySelector('.disc') : body).classList.add('loading');
  if (tabs.discussion) readDiscussion(mine, fresh);
  if (!tabs.diff) return;
  rv.closeBoxes?.();
  Object.assign(rv, { revision: null, agent: null, compose: null, onThreads: null, closeBoxes: null });
  bodies.get('diff').inert = true;
  rv.onDrafts?.();
  const token = mine.load = {};
  const done = (nodes) => {
    if (current !== mine || mine.load !== token) return;
    const body = tabBody('diff', nodes);
    bodies.get('diff').replaceWith(body);
    bodies.set('diff', body);
  };
  getJson(`api/diff/${row.repo}/${row.number}${fresh ? '?fresh=1' : ''}`).then((data) => {
    if (current !== mine || mine.load !== token) return;
    done(diffTab(data, row, rv, mine));
  }, (e) => done(failed(e)));
}

/** Switch between the inset and full-window views without rebuilding the tabs. */
function sizeButton() {
  const button = h('button', { onclick: () => {
    panel.classList.toggle('maximized');
    update();
  } });
  function update() {
    const full = panel.classList.contains('maximized');
    button.title = full ? 'Restore size' : 'Maximize';
    button.setAttribute('aria-label', button.title);
    button.textContent = full ? '❐' : '⛶';
  }
  update();
  return button;
}
