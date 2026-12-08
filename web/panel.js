// The side panel of one PR, beside the table: a diff tab and a discussion tab.

import { h, extLink } from './dom.js';
import { rowKey } from './model.js';
import { people } from './cells.js';
import { renderDiff } from './diff.js';
import { renderDiscussion } from './discussion.js';

/** Each tab reads `/api/<id>/<repo>/<number>` and gives the JSON to `render`. */
const TABS = [
  { id: 'diff', label: 'Diff', render: renderDiff },
  { id: 'discussion', label: 'Discussion', render: renderDiscussion },
];
const WIDTH_KEY = 'pr-triage.panel-width';
const MIN_WIDTH = 360;
/** Width that the table keeps when the panel grows. */
const TABLE_MIN = 200;

const panel = document.getElementById('panel');
/** The open PR as `{row, ctx, bodies, buttons}`. `bodies` holds the element of each loaded tab. */
let current = null;
/** The tab that shows. It stays when another PR opens. */
let tab = 'diff';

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

/** Opens the panel of the row. A second call for the same row closes it. */
export function openPanel(row, ctx) {
  const same = panelKey() === rowKey(row);
  closePanel();
  if (same) return;
  const buttons = new Map(TABS.map((t) => [t.id, h('button', { role: 'tab', onclick: () => select(t.id) }, t.label)]));
  current = { row, ctx, bodies: new Map(), buttons };
  mark(true);
  panel.replaceChildren(
    grip(),
    h('header', { class: 'panel-head' },
      h('div', { class: 'panel-title' }, extLink(row.url, h('span', { class: 'muted' }, `#${row.number} `), row.title)),
      h('div', { class: 'panel-bar' },
        h('span', { class: 'tabs', role: 'tablist' }, [...buttons.values()]),
        h('span', { class: 'panel-assignees' }, h('span', { class: 'muted' }, 'Assigned'),
          row.assignees?.length ? people(row.assignees, ctx, row.repo) : h('span', { class: 'muted' }, 'nobody')),
        h('span', { class: 'spacer' }),
        h('button', { title: 'Load this tab again', onclick: reload }, '↻'),
        h('button', { title: 'Close (Esc)', onclick: closePanel }, '✕'))));
  panel.style.width = localStorage.getItem(WIDTH_KEY) ?? '';
  panel.hidden = false;
  select(tab);
}

function select(id) {
  tab = id;
  if (!current.bodies.has(id)) load(TABS.find((t) => t.id === id));
  for (const [k, b] of current.buttons) b.setAttribute('aria-selected', String(k === id));
  for (const [k, body] of current.bodies) body.hidden = k !== id;
}

function reload() {
  current.bodies.get(tab)?.remove();
  current.bodies.delete(tab);
  select(tab);
}

async function load(t) {
  const { row, ctx, bodies } = current;
  const body = h('div', { class: `panel-body tab-${t.id}` }, h('p', { class: 'muted pad' }, 'Loading.'));
  bodies.set(t.id, body);
  panel.append(body);
  try {
    const res = await fetch(`/api/${t.id}/${row.repo}/${row.number}`);
    const data = await res.json();
    if (!res.ok) throw new Error(data.error ?? res.statusText);
    body.replaceChildren(...t.render(data, row, ctx));
  } catch (e) {
    body.replaceChildren(h('p', { class: 'bad pad' }, `${e.message} `, h('button', { onclick: reload }, 'Try again')));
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
