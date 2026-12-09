// The side panel of one PR, beside the table: a discussion tab and a diff tab.

import { h, extLink } from './dom.js';
import { rowKey } from './model.js';
import { assigneesButton } from './cells.js';
import { renderDiff } from './diff.js';
import { renderDiscussion } from './discussion.js';
import { makeReview, reviewButtons } from './review.js';

/**
 * Each tab reads `/api/<id>/<repo>/<number>`. `render(data, row, loads, rv)` gives the nodes of
 * the tab; `loads` holds the promise of the response of each tab, and `rv` is the review state.
 */
const TABS = [
  { id: 'discussion', label: 'Discussion', render: (data, row, loads, rv) => renderDiscussion(data, rv) },
  { id: 'diff', label: 'Diff', render: (data, row, loads, rv) => renderDiff(data, row, loads.discussion, rv) },
];
const WIDTH_KEY = 'pr-triage.panel-width';
const MIN_WIDTH = 360;
/** Width that the table keeps when the panel grows. */
const TABLE_MIN = 200;

const panel = document.getElementById('panel');
/**
 * The open PR as `{row, bodies, buttons, load, rv}`. `bodies` holds the element of each tab, `load`
 * names the newest read, and `rv` is the review state.
 */
let current = null;
/** The tab that shows. */
let tab = TABS[0].id;

/** The key of the row whose panel is open, or null. */
export const panelKey = () => current && rowKey(current.row);

function mark(on) {
  document.querySelector(`tr.row[data-key="${CSS.escape(panelKey())}"]`)?.classList.toggle('paneled', on);
}

export function closePanel() {
  if (!current) return;
  mark(false);
  current = null;
  panel.hidden = true;
  panel.replaceChildren();
}

/** Opens the panel of the row at a tab. A second call for the same row and tab closes it. */
export function openPanel(row, ctx, id) {
  if (panelKey() === rowKey(row)) {
    if (id === tab) closePanel();
    else select(id);
    return;
  }
  // The bodies of the PR before stay in view until the new ones are ready.
  const bodies = new Map(TABS.map((t) => [t.id, current?.bodies.get(t.id) ?? h('div', { class: `panel-body tab-${t.id}` }, h('p', { class: 'muted pad' }, 'Loading.'))]));
  if (current) mark(false);
  const buttons = new Map(TABS.map((t) => [t.id, h('button', { role: 'tab', onclick: () => select(t.id) }, t.label)]));
  // A write that ends after the panel shows another PR changes nothing in the panel.
  const rv = makeReview(row, ctx, (data) => current?.rv === rv && showDiscussion(data));
  current = { row, bodies, buttons, rv };
  mark(true);
  panel.replaceChildren(
    grip(),
    h('header', { class: 'panel-head' },
      h('div', { class: 'panel-title' }, extLink(row.url, h('span', { class: 'muted' }, `#${row.number} `), row.title)),
      h('div', { class: 'panel-bar' },
        h('span', { class: 'tabs', role: 'tablist' }, [...buttons.values()]),
        assignees(row, ctx),
        h('span', { class: 'spacer' }),
        reviewButtons(current.rv),
        extLink(row.url, h('span', { class: 'icon icon-github', title: 'Open on GitHub', role: 'img', 'aria-label': 'Open on GitHub' })),
        h('button', { title: 'Read the diff and the discussion again', onclick: () => load(true) }, '↻'),
        h('button', { title: 'Close (Esc)', onclick: closePanel }, '✕'))),
    ...bodies.values());
  panel.style.width = localStorage.getItem(WIDTH_KEY) ?? '';
  panel.hidden = false;
  select(id);
  load(false);
}

const assignees = (row, ctx) => assigneesButton(row, ctx, 'nobody', 'Assigned');

/** Shows a new version of the row in the panel header, if the panel is open for that PR. */
export function updatePanel(row, ctx) {
  if (panelKey() !== rowKey(row)) return;
  current.row = current.rv.row = row;
  panel.querySelector('.panel-assignees').replaceWith(assignees(row, ctx));
  panel.querySelector('.panel-review').replaceWith(reviewButtons(current.rv));
}

/** Shows a new discussion response in the discussion tab, the diff threads and the header. */
function showDiscussion(data) {
  const { rv, bodies } = current;
  rv.data = data;
  panel.querySelector('.panel-review').replaceWith(reviewButtons(rv));
  const old = bodies.get('discussion');
  const top = old.querySelector('.disc')?.scrollTop ?? 0;
  const body = h('div', { class: 'panel-body tab-discussion', hidden: tab !== 'discussion' }, renderDiscussion(data, rv));
  old.replaceWith(body);
  bodies.set('discussion', body);
  const list = body.querySelector('.disc');
  if (list) list.scrollTop = top;
  rv.onThreads?.(data);
}

function select(id) {
  tab = id;
  for (const [k, b] of current.buttons) b.setAttribute('aria-selected', String(k === id));
  for (const [k, body] of current.bodies) body.hidden = k !== id;
}

/** Reads each tab and then replaces its body. `fresh` makes the server build the responses again. */
function load(fresh) {
  const mine = current;
  const token = mine.load = {};
  const { row, bodies } = mine;
  const loads = Object.fromEntries(TABS.map((t) => [t.id, fetch(`/api/${t.id}/${row.repo}/${row.number}${fresh ? '?fresh=1' : ''}`).then(async (res) => {
    const data = await res.json();
    if (!res.ok) throw new Error(data.error ?? res.statusText);
    return data;
  })]));
  loads.discussion.then((data) => {
    if (current !== mine || mine.load !== token) return;
    mine.rv.data = data;
    panel.querySelector('.panel-review').replaceWith(reviewButtons(mine.rv));
  }, () => {});
  for (const t of TABS) {
    const old = bodies.get(t.id);
    if (old.querySelector('.dbar')) old.classList.add('loading');
    const done = (...nodes) => {
      if (current !== mine || mine.load !== token) return;
      const body = h('div', { class: `panel-body tab-${t.id}`, hidden: tab !== t.id }, nodes);
      bodies.get(t.id).replaceWith(body);
      bodies.set(t.id, body);
    };
    loads[t.id].then(
      (data) => done(...t.render(data, row, loads, mine.rv)),
      (e) => done(h('p', { class: 'bad pad' }, `${e.message} `, h('button', { onclick: () => load(false) }, 'Try again'))));
  }
}

/** The handle at the left edge that changes the panel width. */
function grip() {
  const el = h('div', { class: 'grip', title: 'Drag to change the width' });
  el.addEventListener('pointerdown', (e) => {
    el.setPointerCapture(e.pointerId);
    const move = (m) => {
      const max = Math.max(MIN_WIDTH, window.innerWidth - TABLE_MIN);
      panel.style.width = `${Math.min(max, Math.max(MIN_WIDTH, window.innerWidth - m.clientX))}px`;
    };
    el.addEventListener('pointermove', move);
    el.addEventListener('pointerup', () => {
      el.removeEventListener('pointermove', move);
      localStorage.setItem(WIDTH_KEY, panel.style.width);
    }, { once: true });
    e.preventDefault();
  });
  return el;
}
