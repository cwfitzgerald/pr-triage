// Application entry: loads data from the API, keeps the view state, and renders the toolbar and the table.

import {
  COLUMNS, COL, LABELS, TOGGLES, makeState, makeLayout, moveColumn, fitWidth, encodeState, decodeState, sameState, builtinViews,
  filterSort, groupRows, groupKey, valueCounts, valueLabel, passToggles, localDate, rowKey, isSnoozed, clickSelect, selectAll,
  assessButton, assessCandidate, assessMarks, legacyDrafts, latest,
} from './model.js';
import { CELLS } from './cells.js';
import { renderDetail } from './detail.js';
import { h, postJson } from './dom.js';
import { openPanel, escapePanel, panelKey, updatePanel, stepPanel } from './panel.js';
import { openAssign } from './assign.js';
import { renderSync, wireSync, syncCardOpen } from './sync.js';
import { renderAssessCard, wireAssess, assessCardOpen } from './assess.js';
import { renderBulk, bulkBusy } from './bulk.js';

const $ = (id) => document.getElementById(id);
const table = $('table');
const colgroup = document.querySelector('#table colgroup');
const thead = document.querySelector('#table thead');
const tbody = document.querySelector('#table tbody');

const app = {
  meta: null,
  rows: [],
  agents: {},
  byKey: new Map(),
  /** Saved views from the server, as `[{name, state}]`. */
  views: [],
  builtins: [],
  state: makeState(),
  /** Column order and widths for the whole tool, as made by `makeLayout`. Not part of a view. */
  layout: makeLayout(null),
  /** Keys of rows with the expanded area open. */
  expanded: new Set(),
  /** `group column=value` ids of collapsed groups. */
  collapsed: new Set(),
  /** Keys of the rows that pass the current filters. */
  shown: new Set(),
  /** Keys of the rows that the table shows, in order: the shown rows outside collapsed groups. */
  visible: [],
  /** Keep the position when an action removes the open PR from the table. */
  panelIndex: 0,
  /** Keys of the selected rows. Each is in `visible`. */
  selected: new Set(),
  /** The key of the last row whose checkbox the user clicked, the start of a shift-click range. */
  anchor: null,
  /** Loaded assessment history by row key: `{assessments}` or `{error}`. */
  history: new Map(),
  /**
   * Built expanded areas by row key, as `{row, node, cols}`. An area is rebuilt when its row object
   * or the shown columns change; the rebuilt area keeps unsaved text (see `keepEdits`).
   */
  details: new Map(),
  /** A hue for each area, spread evenly over the sorted areas. */
  areaHues: new Map(),
  /** The `rows_version` of `/api/meta` when the rows loaded. */
  rowsVersion: null,
  /** Keys of the rows whose refresh runs, and the time of the last refresh of each row. */
  refreshing: new Set(),
  refreshedAt: new Map(),
  /** The time of the last good refresh of each row, as ISO text. */
  checkedAt: new Map(),
  /** The state of each row that the triage pass has queued or running, by row key. */
  assessMarks: new Map(),
};

/** Permission maps by repo slug, from `/api/meta`. */
const permissions = () => Object.fromEntries((app.meta?.repos ?? []).map((r) => [r.slug, r.permissions ?? {}]));

const ctx = () => ({
  me: app.meta?.me, now: Date.now(), today: localDate(Date.now()), permissions: permissions(), patch, areaHue: (a) => app.areaHues.get(a) ?? 0,
  openPanel: (row, tab) => openPanel(row, ctx(), tab),
  agent: (row) => app.agents[rowKey(row)],
  agentChanged: (row, turn) => {
    const key = rowKey(row);
    if (!turn) {
      if (app.agents[key]) {
        delete app.agents[key];
        render();
      }
      return;
    }
    if (app.agents[key]?.status === turn.status && app.agents[key]?.head === turn.head) return;
    app.agents[key] = { head: turn.head, status: turn.status };
    render();
  },
  adjacent: (row, delta) => {
    const i = app.visible.indexOf(rowKey(row));
    const index = i < 0 ? app.panelIndex + Math.min(delta, 0) : i + delta;
    return app.byKey.get(app.visible[index]);
  },
  assign: (anchor, row) => openAssign(anchor, row, ctx()), setAssignees, replaceRow, flash,
  refresh: refreshRow, refreshing: (row) => app.refreshing.has(rowKey(row)),
  queueCommand: (slug) => app.meta?.repos.find((r) => r.slug === slug)?.queue_command,
  rowsByKey: app.byKey, reveal,
  checkedAt: (row) => latest(app.checkedAt.get(rowKey(row)), app.meta?.repos.find((r) => r.slug === row.repo)?.last_sync_at),
  assessState: (row) => app.assessMarks.get(rowKey(row)),
});

// API.

async function api(method, path, body) {
  const res = await fetch(path, {
    method,
    headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await res.text();
  if (!res.ok) throw new Error(`${method} ${path}: ${res.status} ${text.slice(0, 200)}`);
  return text ? JSON.parse(text) : null;
}

const rowPath = (row) => `${row.repo.split('/').map(encodeURIComponent).join('/')}/${row.number}`;

function setRows(rows) {
  app.rows = rows;
  app.byKey.clear();
  for (const r of rows) app.byKey.set(rowKey(r), r);
  app.history.clear();
  const areas = [...new Set(rows.flatMap((r) => r.areas ?? []))].sort();
  app.areaHues = new Map(areas.map((a, i) => [a, Math.round((i * 360) / areas.length + 200) % 360]));
}

async function loadRows(onlyNew = false) {
  const data = await api('GET', onlyNew ? `api/rows?after=${app.assessmentId}` : 'api/rows');
  const changed = data.agents && JSON.stringify(data.agents) !== JSON.stringify(app.agents);
  if (changed) app.agents = data.agents;
  if (!data.rows) {
    if (changed) render();
    return;
  }
  app.assessmentId = data.assessment_id;
  setRows(data.rows);
  render();
  renderAssess();
  const open = app.byKey.get(panelKey());
  if (open) updatePanel(open, ctx());
}

/**
 * Reads the facts of a row again from GitHub and shows the new row. With `auto`, a row that had a
 * refresh in the last minute gets none, and a refusal during a sync shows nothing. Returns the new
 * row, or null.
 */
async function refreshRow(row, auto = false) {
  const key = rowKey(row);
  if (app.refreshing.has(key) || (auto && Date.now() - (app.refreshedAt.get(key) ?? 0) < 60000)) return null;
  app.refreshedAt.set(key, Date.now());
  app.refreshing.add(key);
  showRefreshing(key);
  try {
    const out = await postJson(`api/refresh/${rowPath(row)}`, {});
    app.checkedAt.set(key, new Date().toISOString());
    replaceRow(out.row);
    if (out.error) flash(`Refresh of #${row.number}: ${out.error}`);
    return out.row;
  } catch (e) {
    if (!auto || e.status !== 409) flash(`Refresh of #${row.number}: ${e.message}`);
    return null;
  } finally {
    app.refreshing.delete(key);
    showRefreshing(key);
  }
}

/** Shows on the refresh button of the row `key` if its refresh runs, with no render of the table. */
function showRefreshing(key) {
  tbody.querySelector(`tr.row[data-key="${CSS.escape(key)}"] .icon-refresh`)?.classList.toggle('busy', app.refreshing.has(key));
}

async function loadViews() {
  app.views = ((await api('GET', 'api/views')).views ?? []).map((v) => ({ name: v.name, state: makeState(v.state) }));
}

/** Puts a new version of a row into the table and the review dialog. */
function replaceRow(next) {
  const key = rowKey(next);
  const old = app.byKey.get(key);
  const i = app.rows.indexOf(old);
  if (i >= 0) app.rows[i] = next;
  app.byKey.set(key, next);
  // A refresh often returns the same row; the table then stays as it is.
  if (JSON.stringify(old) !== JSON.stringify(next)) render();
  updatePanel(next, ctx());
}

/**
 * Makes each `[login, assigned]` change on GitHub. The row shows the result at once. If a change
 * fails, the row goes back to the assignees that the server has, and the toolbar shows the error.
 */
async function setAssignees(row, changes) {
  const key = rowKey(row);
  const show = (assignees) => replaceRow({ ...app.byKey.get(key), assignees });
  let known = row.assignees ?? [];
  show(changes.reduce((list, [login, on]) => (on ? [...list, login] : list.filter((l) => l !== login)), known));
  try {
    for (const [login, on] of changes) known = (await changeAssignee(row, login, on)).assignees;
  } catch (e) {
    if (e.row) known = e.row.assignees;
    flash(`#${row.number}: ${e.message}`);
  }
  show(known);
}

/** After a lost response, read the assignment from GitHub before reporting failure. */
async function changeAssignee(row, login, assigned) {
  try {
    return await postJson(`api/assignee/${rowPath(row)}`, { login, assigned });
  } catch (e) {
    if (e.status && e.status < 500) throw e;
    const latest = await refreshRow(row);
    if (!latest) throw new Error('Assignment uncertain. Refresh this PR to check.');
    if (latest.assignees.some((l) => l.toLowerCase() === login.toLowerCase()) === assigned) return latest;
    throw Object.assign(e, { row: latest });
  }
}

/**
 * Sends a change of the user state of a row. For a change from the expanded area (`fromDetail`),
 * the area shows "saved", and if the row leaves the list, a notice offers to undo the change.
 */
async function patch(row, body, fromDetail = false) {
  const key = rowKey(row);
  const before = Object.fromEntries(Object.keys(body).map((k) => [k, row.user?.[k] ?? null]));
  const wasShown = app.shown.has(key);
  try {
    const next = await api('PATCH', `api/user-state/${rowPath(row)}`, body);
    replaceRow(next);
  } catch (e) {
    flash(e.message);
    return;
  }
  if (!fromDetail) return;
  const saved = app.details.get(key)?.node.querySelector('.saved');
  if (saved) {
    saved.hidden = false;
    setTimeout(() => { saved.hidden = true; }, 2000);
  }
  if (wasShown && !app.shown.has(key)) {
    const what = 'snoozed_until' in body || 'snooze_until_change' in body ? 'Snoozed' : 'Changed';
    notice(`${what} #${row.number}; it left the list.`, () => patch(app.byKey.get(key), before));
  }
}

async function loadHistory(row) {
  const key = rowKey(row);
  try {
    app.history.set(key, await api('GET', `api/history/${rowPath(row)}`));
  } catch (e) {
    app.history.set(key, { error: e.message });
  }
  const d = app.details.get(key);
  if (d) d.row = null;
  render();
}

async function loadLayout() {
  app.layout = makeLayout((await api('GET', 'api/layout')).layout);
}

function saveLayout() {
  api('PUT', 'api/layout', { layout: app.layout }).catch((e) => flash(e.message));
}

let flashTimer;
function flash(msg) {
  const status = $('panel-status') ?? $('status');
  $('status').textContent = '';
  status.textContent = msg;
  clearTimeout(flashTimer);
  flashTimer = setTimeout(() => { status.textContent = ''; }, 8000);
}

let noticeTimer;
/** Shows a short message in the toolbar with an Undo button that calls `undo`. */
function notice(msg, undo) {
  const el = $('notice');
  const clear = () => { el.replaceChildren(); clearTimeout(noticeTimer); };
  el.replaceChildren(msg, ' ', h('button', { onclick: () => { clear(); undo(); } }, 'Undo'));
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(clear, 10000);
}

// State.

function setState(part) {
  app.state = makeState({ ...app.state, ...part });
  const q = encodeState(app.state);
  history.replaceState(null, '', q ? `?${q}` : location.pathname);
  render();
}

function allViews() {
  return [...app.builtins.map((v) => ({ ...v, builtin: true })), ...app.views];
}

/** The view whose state equals the current state, if any. A saved view wins over a built-in one. */
function currentView() {
  const all = allViews();
  return all.reverse().find((v) => sameState(v.state, app.state)) ?? null;
}

// Rendering.

/** The shown columns in layout order. */
const visibleCols = () => app.layout.order.filter((id) => app.state.cols.includes(id));

/** The columns that stay in place when the table scrolls sideways, while they lead the shown columns. */
const STICKY = ['pin', 'number', 'title'];
function stickyCols() {
  const ids = visibleCols();
  const n = ids.findIndex((id) => !STICKY.includes(id));
  return ids.slice(0, n < 0 ? ids.length : n);
}

/** The width of the checkbox column, the first column. It always sticks. */
const SELECT_WIDTH = 24;

/** Sets the left offset of each sticky column from the current column widths. */
function placeSticky() {
  let left = SELECT_WIDTH;
  for (const id of stickyCols()) {
    table.style.setProperty(`--left-${id}`, `${left}px`);
    left += parseFloat(colgroup.querySelector(`col[data-col="${id}"]`).style.width);
  }
}

/** The least width of a column, and of a people column (one picture and the padding). */
const MIN_WIDTH = 16, MIN_PEOPLE_WIDTH = 42;
const minWidth = (id) => COL[id].minWidth ?? (COL[id].people ? MIN_PEOPLE_WIDTH : MIN_WIDTH);

/** The width of a column in pixels: the user's, else the default, and not under its least width. */
const colWidth = (id) => Math.max(minWidth(id), app.layout.widths[id] ?? COL[id].width);

const HEAD_HINT = 'Click to sort. Shift-click to add a sort key. Drag to move. Drag the right edge to resize.';

function render() {
  const c = ctx();
  const rows = filterSort(app.rows, app.state, c);
  app.shown = new Set(rows.map(rowKey));
  // A focused row, or a focused control of a row, keeps the focus in the new row.
  const tr = document.activeElement?.closest?.('tbody tr.row');
  const controls = (row) => [row, ...row.querySelectorAll('a, button, input')];
  const at = tr && controls(tr).indexOf(document.activeElement);
  renderHead();
  const previous = app.visible.indexOf(panelKey());
  if (previous >= 0) app.panelIndex = previous;
  renderBody(rows, c);
  const next = tr && tbody.querySelector(`tr.row[data-key="${CSS.escape(tr.dataset.key)}"]`);
  if (next) controls(next)[at]?.focus({ preventScroll: true });
  renderToolbar(rows.length);
  const visible = new Set(app.visible);
  setSelection(new Set([...app.selected].filter((k) => visible.has(k))));
}

/** Sets the selected rows and shows them on the rows, the header checkbox and the bulk bar. */
function setSelection(selected) {
  app.selected = selected;
  for (const tr of tbody.querySelectorAll('tr.row')) {
    const on = selected.has(tr.dataset.key);
    tr.classList.toggle('selected', on);
    tr.querySelector('input.sel').checked = on;
  }
  const all = thead.querySelector('input.sel');
  all.checked = selected.size > 0 && selected.size === app.visible.length;
  all.indeterminate = selected.size > 0 && !all.checked;
  renderBulk(app.visible.filter((k) => selected.has(k)).map((k) => app.byKey.get(k)), {
    ...ctx(),
    changeAssignee,
    rowOf: (key) => app.byKey.get(key),
    clear: () => setSelection(new Set()),
    // After a bulk action, the rows that it tried leave the selection, and the failed rows that the table shows are selected.
    finish: (tried, failed) => setSelection(new Set([...[...app.selected].filter((k) => !tried.has(k)), ...app.visible.filter((k) => failed.has(k))])),
  });
}

/** The classes of a cell of a sticky column; the last sticky column has an edge. */
const stickClass = (sticky, id) => (!sticky.includes(id) ? '' : id === sticky.at(-1) ? ' stick stick-last' : ' stick');
/** The classes of a cell of the checkbox column, which has the edge if no other column sticks. */
const selectClass = (sticky) => (sticky.length ? ' stick' : ' stick stick-last');

function renderHead() {
  const { sort, filters } = app.state;
  const ids = visibleCols();
  // The table is as wide as its columns; a wider table scrolls to the right. In a wider window the
  // filler column takes the free width, so the rows reach the right edge.
  colgroup.replaceChildren(h('col', { style: `width:${SELECT_WIDTH}px` }),
    ...ids.map((id) => h('col', { 'data-col': id, style: `width:${colWidth(id)}px` })), h('col'));
  table.style.width = `${ids.reduce((sum, id) => sum + colWidth(id), SELECT_WIDTH)}px`;
  placeSticky();
  const sticky = stickyCols();
  thead.replaceChildren(h('tr', null, h('th', { class: `col-select${selectClass(sticky)}` },
    h('input', { type: 'checkbox', class: 'sel', title: 'Select all shown PRs, or none', 'aria-label': 'Select all shown PRs' })), ids.map((id) => {
    const i = sort.findIndex((k) => k.col === id);
    const mark = i < 0 ? '' : (sort[i].dir < 0 ? '▼' : '▲') + (sort.length > 1 ? i + 1 : '');
    return h('th', {
      class: `col-${id}${filters[id] ? ' filtered' : ''}${stickClass(sticky, id)}`, 'data-col': id, draggable: 'true',
      title: COL[id].help ? `${COL[id].help}\n${HEAD_HINT}` : HEAD_HINT,
      'aria-sort': i === 0 ? (sort[0].dir < 0 ? 'descending' : 'ascending') : null,
      'aria-label': COL[id].label,
    }, h('span', { class: 'label' }, COL[id].head ?? COL[id].label, mark && h('span', { class: 'sort' }, mark)),
    h('span', { class: 'resizer', title: 'Drag to resize. Double-click to fit.' }));
  }), h('th', { class: 'filler' })));
}

function renderBody(rows, c) {
  const cols = visibleCols().map((id) => COL[id]);
  const span = cols.length + 2;
  const sticky = stickyCols();
  const selTd = `col-select${selectClass(sticky)}`;
  app.visible = [];
  const tdClass = Object.fromEntries(cols.map((col) => [col.id,
    `col-${col.id}${col.llm ? ' llm' : ''}${colWidth(col.id) < col.compactBelow ? ' compact' : ''}${stickClass(sticky, col.id)}`]));
  const out = [];
  const groups = app.state.group ? groupRows(rows, app.state.group, c) : [{ key: null, rows }];
  for (const g of groups) {
    if (g.key !== null) {
      const id = `${app.state.group}=${g.key}`;
      const closed = app.collapsed.has(id);
      out.push(h('tr', { class: 'group', 'data-group': id },
        h('td', { colspan: span },
          h('span', { class: 'caret' }, closed ? '▸' : '▾'), ` ${g.label} `,
          h('span', { class: 'muted' }, String(g.rows.length)))));
      if (closed) continue;
    }
    for (const [i, r] of g.rows.entries()) {
      const key = rowKey(r);
      const open = app.expanded.has(key);
      app.visible.push(key);
      out.push(h('tr', {
        class: `row stale-${r.stale}${i % 2 ? ' alt' : ''}${open ? ' open' : ''}${key === panelKey() ? ' paneled' : ''}${isSnoozed(r, c.today) ? ' snoozed' : ''}`, 'data-key': key, tabindex: 0,
        'aria-expanded': String(open),
      }, h('td', { class: selTd }, h('input', { type: 'checkbox', class: 'sel', 'aria-label': `Select #${r.number}` })), cols.map((col) => h('td', { class: tdClass[col.id] }, col.id === 'title' ? CELLS.title(r, c) : h('span', { class: 'cell' }, CELLS[col.id](r, c)))), h('td', { class: 'filler' })));
      if (open) out.push(h('tr', { class: 'detail' }, h('td', { colspan: span }, detailFor(r))));
    }
  }
  $('empty').hidden = rows.length > 0;
  // Focus in an expanded area moves to the same field of the rebuilt area.
  const focused = document.activeElement;
  const focusKey = focused?.name && focused.closest('tr.detail')?.previousElementSibling?.dataset.key;
  tbody.replaceChildren(...out);
  if (focusKey && document.activeElement !== focused) app.details.get(focusKey)?.node.querySelector(`[name="${focused.name}"]`)?.focus();
}

const detailCtx = {
  get me() { return app.meta?.me; },
  get root() { return app.meta?.root; },
  patch,
  loadHistory,
  history: app.history,
  rowsByKey: app.byKey,
  cols: () => app.state.cols,
  get permissions() { return permissions(); },
  reveal,
  assess: (row) => startAssess({ slug: row.repo, numbers: [row.number] }),
};

function detailFor(row) {
  const key = rowKey(row);
  const cols = app.state.cols.join();
  const d = app.details.get(key);
  if (d?.row === row && d.cols === cols) return d.node;
  const node = renderDetail(row, detailCtx);
  if (d) keepEdits(d.node, node);
  app.details.set(key, { row, node, cols });
  return node;
}

/** Copies the unsaved text of the named fields of an old expanded area to its rebuilt area. */
function keepEdits(from, to) {
  for (const el of from.querySelectorAll('[name][data-dirty]')) {
    const t = to.querySelector(`[name="${el.name}"]`);
    if (!t) continue;
    t.value = el.value;
    t.dataset.dirty = '';
  }
}

/**
 * Opens the row with the key, scrolls to it and marks it for a moment. A row that the list does not
 * show is found with a search for its reference; a collapsed group that holds it opens.
 */
function reveal(key) {
  const row = app.byKey.get(key);
  if (!row) return;
  if (app.state.group) app.collapsed.delete(`${app.state.group}=${groupKey(row, app.state.group, ctx())}`);
  app.expanded.add(key);
  if (app.shown.has(key)) render();
  else setState({ search: key });
  const tr = tbody.querySelector(`tr[data-key="${CSS.escape(key)}"]`);
  if (!tr) return;
  tr.scrollIntoView({ block: 'center' });
  tr.classList.add('flash');
  setTimeout(() => tr.classList.remove('flash'), 1500);
}

function renderToolbar(shownCount) {
  const cur = currentView();
  const sel = $('view');
  sel.replaceChildren(...[
    !cur && h('option', { value: '', selected: true }, 'Custom'),
    h('optgroup', { label: 'Built-in' }, app.builtins.map((v) =>
      h('option', { value: `b:${v.name}`, selected: cur?.builtin && cur.name === v.name }, v.name))),
    app.views.length > 0 && h('optgroup', { label: 'Saved' }, app.views.map((v) =>
      h('option', { value: `s:${v.name}`, selected: cur && !cur.builtin && cur.name === v.name }, v.name))),
  ].filter(Boolean));
  $('delete-view').disabled = !cur || !!cur.builtin;

  const search = $('search');
  if (search.value !== app.state.search) search.value = app.state.search;
  $('group').value = app.state.group ?? '';
  for (const [t, box] of toggleBoxes) box.checked = app.state.toggles[t];
  $('count').textContent = `${shownCount} of ${app.rows.length}`;

  const chips = Object.entries(app.state.filters).map(([id, vals]) => h('span', { class: 'fchip' },
    `${COL[id].label}: ${vals.map((v) => valueLabel(COL[id], v)).join(', ')} `,
    h('button', { title: 'Remove filter', onclick: () => setFilter(id, []) }, '×')));
  if (chips.length > 1) chips.push(h('button', { onclick: () => setState({ filters: {} }) }, 'Clear filters'));
  $('chips').replaceChildren(...chips);
  $('chips').hidden = !chips.length;
}

function setFilter(id, vals) {
  setState({ filters: { ...app.state.filters, [id]: vals } });
}

/** Lists with more values than this get a text box to narrow them. */
const LONG_LIST = 10;

/**
 * Builds the filter panel: one list for each discrete column with two values or more, or with an
 * active filter.
 */
function renderFilterPanel() {
  const c = ctx();
  const base = app.rows.filter((r) => passToggles(r, app.state.toggles, c));
  const lists = [];
  for (const col of COLUMNS.filter((x) => x.key)) {
    const active = app.state.filters[col.id] ?? [];
    const counts = new Map(valueCounts(base, col.id, c));
    for (const v of active) if (!counts.has(v)) counts.set(v, 0);
    if (counts.size < 2 && !active.length) continue;
    // Values with no rank order list the most common first.
    const entries = col.order ? [...counts] : [...counts].sort((x, y) => y[1] - x[1]);
    const items = entries.map(([v, n]) => h('label', { 'data-text': valueLabel(col, v).toLowerCase() },
      h('input', {
        type: 'checkbox', checked: active.includes(v),
        onchange: (e) => {
          const next = new Set(app.state.filters[col.id] ?? []);
          if (e.target.checked) next.add(v); else next.delete(v);
          setFilter(col.id, [...next]);
        },
      }), h('span', null, valueLabel(col, v)), h('span', { class: 'n' }, String(n))));
    // A long list shows its first values and the checked ones; the text box finds the others.
    const narrowTo = (q) => items.forEach((it, i) => {
      it.hidden = !it.querySelector('input').checked && (q ? !it.dataset.text.includes(q) : i >= LONG_LIST);
    });
    const narrow = counts.size > LONG_LIST && h('input', {
      type: 'search', placeholder: `Find (${counts.size})`, class: 'narrow',
      oninput: (e) => narrowTo(e.target.value.toLowerCase()),
    });
    if (narrow) narrowTo('');
    lists.push(h('fieldset', null, h('legend', null, col.label), narrow, h('div', { class: 'values' }, items)));
  }
  $('filter-panel').replaceChildren(...lists);
}

/** Lists all columns in layout order. Showing or hiding a column does not move it. */
function renderColumnPanel() {
  const shown = new Set(app.state.cols);
  $('column-panel').replaceChildren(...app.layout.order.map((id) => h('label', null,
    h('input', {
      type: 'checkbox', checked: shown.has(id),
      onchange: (e) => setState({ cols: e.target.checked ? [...app.state.cols, id] : app.state.cols.filter((x) => x !== id) }),
    }), ` ${COL[id].label}`)),
  h('div', { class: 'buttons' },
    h('button', { onclick: () => { setState({ cols: undefined }); renderColumnPanel(); } }, 'Default columns'),
    h('button', {
      onclick: () => {
        if (!confirm('Reset the order and widths of all columns?')) return;
        setLayout(makeLayout(null));
        renderColumnPanel();
      },
    }, 'Reset layout')));
}

function setLayout(layout) {
  app.layout = layout;
  saveLayout();
  render();
}

// Sync.

const syncing = () => (app.meta?.repos ?? []).some((r) => r.syncing);
let pollTimer = null;
/** True while a read of `/api/meta` runs. A tick skips while it runs. */
let polling = false;
/** Increments at each read of `/api/meta` and at each sync start. */
let pollSeq = 0;
/** The `pollSeq` of the shown meta. A read that started before it is dropped. */
let pollShown = 0;

/** Reads `/api/meta` and shows it. Loads the rows when a sync wrote them. Stops the poll when nothing runs. */
async function pollTick() {
  if (polling) return;
  polling = true;
  const seq = ++pollSeq;
  try {
    const meta = await api('GET', 'api/meta');
    if (seq > pollShown) {
      pollShown = seq;
      const assessing = app.meta?.assess;
      app.meta = meta;
      renderSync(app.meta);
      renderAssess();
      // A run stores each assessment when it is ready, so the rows load during the run and after it.
      if (assessing || meta.assess) loadRows(true).catch((e) => flash(e.message));
      if (meta.rows_version !== app.rowsVersion) {
        // After a failed read, the next tick reads the rows again.
        await loadRows().then(() => { app.rowsVersion = meta.rows_version; }, (e) => flash(e.message));
      }
    }
  } catch (e) {
    flash(e.message);
  } finally {
    polling = false;
  }
  if (!syncing() && !app.meta.warm && !app.meta.assess && !syncCardOpen() && !assessCardOpen()) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
}

/** Polls `/api/meta` while a sync, a panel fill or a triage pass runs, or while the sync card or the Assess card is open. */
function pollMeta() {
  pollTimer ??= setInterval(pollTick, 1500);
}

/** Starts a quick sync, or a full sync with `full`. */
async function startSync(full) {
  if (syncing()) return;
  try {
    await api('POST', 'api/sync', full ? { full } : {});
  } catch (e) {
    flash(e.message);
    return;
  }
  pollShown = ++pollSeq;
  for (const r of app.meta.repos) r.syncing = true;
  renderSync(app.meta);
  renderAssess();
  pollMeta();
}

// Triage pass.

/**
 * Shows the Assess button (the candidate count, the progress of a run, or the failures of the last
 * run), the Assess card, and the marks of the rows that a run has queued or running.
 */
function renderAssess() {
  const b = assessButton(app.meta, app.rows.filter(assessCandidate).length);
  const btn = $('assess');
  btn.classList.toggle('busy', b.running);
  btn.style.setProperty('--fill', b.fill ?? 0);
  btn.querySelector('.assess-label').textContent = b.label;
  $('assess-stop').hidden = !b.running;
  $('assess-result').textContent = b.result;
  $('assess-result').title = b.title;
  renderAssessCard(app.meta, app.byKey);
  const marks = assessMarks(app.meta?.assess);
  if ([...marks].join() !== [...app.assessMarks].join()) {
    app.assessMarks = marks;
    render();
  }
}

/** Starts a triage pass: of the candidates, or of the PRs that `body` names. */
async function startAssess(body = {}) {
  try {
    await api('POST', 'api/assess', body);
  } catch (e) {
    flash(e.message);
    return;
  }
  pollShown = ++pollSeq;
  app.meta.assess = { done: 0, total: null, failed: 0, started_at: new Date().toISOString() };
  renderAssess();
  pollMeta();
}

// Events.

const toggleBoxes = new Map();

/** True while a resize gesture is in progress or has just ended, so the header click does not sort. */
let resizing = false;

function onHeaderClick(e) {
  if (e.target.closest('th.col-select')) return setSelection(selectAll(app.selected, app.visible));
  const th = e.target.closest('th[data-col]');
  if (!th || resizing || e.target.closest('.resizer')) return;
  const id = th.dataset.col;
  const sort = app.state.sort;
  const i = sort.findIndex((k) => k.col === id);
  if (e.shiftKey) {
    setState({ sort: i < 0 ? [...sort, { col: id, dir: COL[id].firstDir ?? 1 }] : sort.map((k, j) => (j === i ? { ...k, dir: -k.dir } : k)) });
  } else {
    setState({ sort: [{ col: id, dir: i === 0 && sort.length === 1 ? -sort[0].dir : COL[id].firstDir ?? 1 }] });
  }
}

/**
 * Moves a column by dragging its header. The drop goes to the gap nearest the pointer: the left or
 * the right edge of the header under it. A marker shows that gap.
 */
function wireColumnDrag() {
  let dragged = null;
  const clear = () => thead.querySelectorAll('.drop-left, .drop-right').forEach((th) => th.classList.remove('drop-left', 'drop-right'));
  /** The target column and side under the pointer, or null if the drop would change nothing. */
  const dropAt = (e) => {
    const th = e.target.closest('th[data-col]');
    if (!dragged || !th) return null;
    const r = th.getBoundingClientRect();
    const side = e.clientX < r.left + r.width / 2 ? 'left' : 'right';
    const order = moveColumn(app.layout.order, app.state.cols, dragged, th.dataset.col, side);
    return order === app.layout.order ? null : { th, side, order };
  };
  thead.addEventListener('dragstart', (e) => {
    if (resizing) {
      e.preventDefault();
      return;
    }
    dragged = e.target.closest('th')?.dataset.col ?? null;
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/plain', dragged ?? '');
  });
  thead.addEventListener('dragover', (e) => {
    if (!dragged) return;
    e.preventDefault();
    clear();
    const at = dropAt(e);
    if (at) at.th.classList.add(`drop-${at.side}`);
  });
  thead.addEventListener('dragleave', clear);
  thead.addEventListener('drop', (e) => {
    e.preventDefault();
    clear();
    const at = dropAt(e);
    dragged = null;
    if (at) setLayout({ ...app.layout, order: at.order });
  });
  thead.addEventListener('dragend', () => { dragged = null; clear(); });
}

/** Resizes a column by dragging the right edge of its header. A double-click fits the content. */
function wireColumnResize() {
  thead.addEventListener('pointerdown', (e) => {
    const handle = e.target.closest('.resizer');
    if (!handle) return;
    e.preventDefault();
    resizing = true;
    const id = handle.parentElement.dataset.col;
    const col = colgroup.querySelector(`col[data-col="${id}"]`);
    const start = e.clientX, startW = colWidth(id), tableW = parseFloat(table.style.width);
    let width = startW;
    let compact = startW < COL[id].compactBelow;
    handle.setPointerCapture(e.pointerId);
    const move = (ev) => {
      // The table grows with the column, so the other columns keep their widths.
      width = Math.max(minWidth(id), startW + ev.clientX - start);
      col.style.width = `${width}px`;
      table.style.width = `${tableW + width - startW}px`;
      placeSticky();
      if (compact !== width < COL[id].compactBelow) {
        compact = !compact;
        for (const td of tbody.querySelectorAll(`td.col-${id}`)) td.classList.toggle('compact', compact);
      }
    };
    // The capture ends on pointerup and on pointercancel.
    const end = () => {
      handle.removeEventListener('pointermove', move);
      handle.removeEventListener('lostpointercapture', end);
      setTimeout(() => { resizing = false; });
      if (width !== startW) setLayout({ ...app.layout, widths: { ...app.layout.widths, [id]: width } });
    };
    handle.addEventListener('pointermove', move);
    handle.addEventListener('lostpointercapture', end);
  });
  thead.addEventListener('dblclick', (e) => {
    const handle = e.target.closest('.resizer');
    if (!handle) return;
    const id = handle.parentElement.dataset.col;
    // In a very wide column nothing is cut or wrapped, so the extent of each cell's content is its natural width.
    colgroup.querySelector(`col[data-col="${id}"]`).style.width = '4000px';
    table.style.width = 'auto';
    const range = document.createRange();
    const cells = [handle.parentElement, ...tbody.querySelectorAll(`td.col-${id}`)];
    // A people column fits its full form, pictures and logins; other columns fit the form that shows.
    const compact = !COL[id].people && colWidth(id) < COL[id].compactBelow;
    if (COL[id].people) for (const c of cells) c.classList.remove('compact');
    const width = fitWidth(id, cells.map((c) => {
      range.selectNodeContents(c.querySelector('.label') ?? c);
      const style = getComputedStyle(c);
      return range.getBoundingClientRect().width + ['paddingLeft', 'paddingRight', 'borderLeftWidth', 'borderRightWidth']
        .reduce((sum, p) => sum + parseFloat(style[p]), 0);
    }));
    // The fitted width keeps the form that was measured on the right side of the compact threshold.
    const below = COL[id].compactBelow;
    const fitted = Math.max(minWidth(id), !below ? width : compact ? Math.min(width, below - 1) : Math.max(width, below));
    setLayout({ ...app.layout, widths: { ...app.layout.widths, [id]: fitted } });
  });
}

function onBodyClick(e) {
  // A click in the checkbox cell toggles the row; a shift-click sets the range from the last toggled row.
  const sel = e.target.closest('td.col-select');
  if (sel) {
    const key = sel.parentElement.dataset.key;
    setSelection(clickSelect(app.selected, app.visible, key, app.anchor, e.shiftKey));
    app.anchor = key;
    return;
  }
  if (e.target.closest('a, button, input, select, textarea, label, summary, tr.detail')) return;
  const g = e.target.closest('tr.group');
  if (g) {
    const id = g.dataset.group;
    if (!app.collapsed.delete(id)) app.collapsed.add(id);
    render();
    return;
  }
  const tr = e.target.closest('tr.row');
  if (!tr || getSelection().toString()) return;
  const key = tr.dataset.key;
  if (!app.expanded.delete(key)) app.expanded.add(key);
  render();
}

async function saveView() {
  const name = prompt('View name')?.trim();
  if (!name) return;
  if (app.builtins.some((v) => v.name === name)) {
    flash('That name is used by a built-in view.');
    return;
  }
  if (app.views.some((v) => v.name === name) && !confirm(`Replace saved view "${name}"?`)) return;
  try {
    await api('PUT', `api/views/${encodeURIComponent(name)}`, { state: app.state });
    await loadViews();
  } catch (e) {
    flash(e.message);
  }
  render();
}

async function deleteView() {
  const cur = currentView();
  if (!cur || cur.builtin || !confirm(`Delete the view "${cur.name}"?`)) return;
  try {
    await api('DELETE', `api/views/${encodeURIComponent(cur.name)}`);
    await loadViews();
  } catch (e) {
    flash(e.message);
  }
  render();
}

function wireToolbar() {
  $('view').addEventListener('change', (e) => {
    const [kind, name] = [e.target.value.slice(0, 1), e.target.value.slice(2)];
    const v = (kind === 'b' ? app.builtins : app.views).find((x) => x.name === name);
    if (v) setState(v.state);
  });
  $('save-view').addEventListener('click', saveView);
  $('delete-view').addEventListener('click', deleteView);
  $('search-clear').addEventListener('click', () => { setState({ search: '' }); $('search').focus(); });

  let searchTimer;
  $('search').addEventListener('input', (e) => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => setState({ search: e.target.value }), 80);
  });

  $('group').replaceChildren(h('option', { value: '' }, 'none'),
    ...COLUMNS.filter((c) => c.key).map((c) => h('option', { value: c.id }, c.label)));
  $('group').addEventListener('change', (e) => setState({ group: e.target.value || null }));

  for (const [t, label] of Object.entries(TOGGLES)) {
    const box = h('input', { type: 'checkbox', onchange: (e) => setState({ toggles: { ...app.state.toggles, [t]: e.target.checked } }) });
    toggleBoxes.set(t, box);
    $('toggles').append(h('label', { class: 'toggle' }, box, ` ${label}`));
  }

  $('filters').addEventListener('toggle', (e) => { if (e.target.open) renderFilterPanel(); });
  $('columns').addEventListener('toggle', (e) => { if (e.target.open) renderColumnPanel(); });
  $('sync').addEventListener('click', () => startSync(false));
  $('sync-full').addEventListener('click', () => startSync(true));
  const stopAssess = () => api('DELETE', 'api/assess').catch((e) => flash(e.message));
  $('assess-stop').addEventListener('click', stopAssess);
  wireAssess({ start: startAssess, stop: stopAssess, reveal, onOpen: () => { pollTick(); pollMeta(); } });
  $('reload').addEventListener('click', () => loadRows().catch((e) => flash(e.message)));
  wireSync(() => { pollTick(); pollMeta(); });
  thead.addEventListener('click', onHeaderClick);
  wireColumnDrag();
  wireColumnResize();

  const theme = $('theme');
  theme.value = document.documentElement.dataset.theme ?? 'auto';
  theme.addEventListener('change', () => {
    document.documentElement.dataset.theme = theme.value;
    localStorage.setItem('pr-triage.theme', theme.value);
  });
  // The expanded area and the empty-list message are as wide as the visible part of the table, so they can center in it.
  // The bulk bar centers in it too.
  const scroll = $('scroll');
  new ResizeObserver(() => $('work').style.setProperty('--view-width', `${scroll.clientWidth}px`)).observe(scroll);
  $('clear-all').addEventListener('click', () => setState({
    search: '', filters: {}, toggles: Object.fromEntries(Object.keys(TOGGLES).map((t) => [t, true])),
  }));
  tbody.addEventListener('click', onBodyClick);
  // A shift-click on a checkbox selects rows, not text.
  tbody.addEventListener('mousedown', (e) => e.shiftKey && e.target.closest('td.col-select') && e.preventDefault());
  // Enter on a focused row toggles its expanded area, and focus stays on the rebuilt row.
  tbody.addEventListener('keydown', (e) => {
    if (e.key !== 'Enter' || !e.target.matches('tr.row')) return;
    const key = e.target.dataset.key;
    if (!app.expanded.delete(key)) app.expanded.add(key);
    render();
    tbody.querySelector(`tr[data-key="${CSS.escape(key)}"]`)?.focus();
  });

  document.addEventListener('click', (e) => {
    for (const d of document.querySelectorAll('details.menu[open]')) if (!d.contains(e.target)) d.open = false;
  });
  document.addEventListener('keydown', (e) => {
    const typing = e.target.closest?.('input, textarea, select');
    const text = e.target.matches?.('textarea, input:not([type=checkbox], [type=radio], [type=button])');
    if (panelKey() && !typing && !e.metaKey && !e.ctrlKey && !e.altKey &&
        (e.key === 'j' || e.key === 'k') && !document.querySelector(':popover-open, details.menu[open]')) {
      e.preventDefault();
      stepPanel(e.key === 'j' ? 1 : -1);
    } else if (e.key === '/' && !text && !panelKey()) {
      e.preventDefault();
      $('search').focus();
    } else if (e.key === 'Escape' && !e.defaultPrevented) {
      // A box that closes at Escape cancels the event. The browser closes an open `auto` popover itself.
      const menus = document.querySelectorAll('details.menu[open]');
      if (document.querySelector('[popover=auto]:popover-open')) return;
      // In the dialog, the first Escape leaves a field. The default action would close the dialog.
      if (panelKey() && (text || e.target.matches('select'))) {
        e.preventDefault();
        e.target.blur();
      } else if (panelKey()) {
        e.preventDefault();
        escapePanel();
      } else if (menus.length) for (const d of menus) d.open = false;
      else if (e.target === $('search')) {
        clearTimeout(searchTimer);
        setState({ search: '' });
        e.target.blur();
      } else if (typing && !e.target.matches('input.sel')) e.target.blur();
      else if (app.selected.size) {
        // A running bulk action keeps its rows.
        if (bulkBusy()) return;
        // The focus leaves the bulk bar before the bar hides.
        if ($('bulk').contains(e.target)) thead.querySelector('input.sel').focus();
        setSelection(new Set());
      }
    }
  });
}

/** Sends the drafts that an earlier version kept in the browser to the server, once. */
async function importDrafts() {
  let keys;
  try {
    keys = Object.keys(localStorage).filter((k) => k === 'pr-triage.drafts' || k.startsWith('pr-triage.agent.'));
  } catch {
    // A browser that blocks site data has no drafts there.
    return;
  }
  if (!keys.length) return;
  await api('POST', 'api/drafts/import', { drafts: legacyDrafts(keys.map((k) => [k, localStorage.getItem(k)]), Date.now()) });
  for (const k of keys) localStorage.removeItem(k);
}

async function init() {
  wireToolbar();
  try {
    const [meta, rows] = await Promise.all([api('GET', 'api/meta'), api('GET', 'api/rows')]);
    app.meta = meta;
    app.rowsVersion = meta.rows_version;
    app.assessmentId = rows.assessment_id;
    app.agents = rows.agents ?? {};
    LABELS.waiting.me = meta.me;
    app.builtins = builtinViews(meta.me);
    setRows(rows.rows);
  } catch (e) {
    tbody.replaceChildren(h('tr', null, h('td', { class: 'bad' }, `Load failed: ${e.message}`)));
    return;
  }
  await Promise.all([loadViews(), loadLayout(), importDrafts()]).catch((e) => flash(e.message));
  app.state = decodeState(location.search);
  render();
  renderSync(app.meta);
  renderAssess();
  // The sync age stays current.
  setInterval(() => renderSync(app.meta), 30000);
  // A command-line assessment can finish while this tab is open.
  setInterval(() => {
    if (!document.hidden && !syncing() && !bulkBusy()) loadRows(true).catch((e) => flash(e.message));
  }, 15000);
  if (syncing() || app.meta.warm || app.meta.assess) pollMeta();
}

init();
