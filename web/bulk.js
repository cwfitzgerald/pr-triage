// The bulk bar: while rows are selected, it floats over the table with their count and the actions
// that change each selected PR. An action sends the writes of single PRs, one after the other.

import { h, postJson } from './dom.js';
import { bulkPlan, plural, rowKey } from './model.js';
import { openAssign } from './assign.js';
import { openBox, closeBox, closeReviewBox } from './review.js';

/** The text of each action: the button, the progress, the result and the confirm, each for a count such as `3 PRs`. */
const ACTIONS = {
  assign: { label: 'Assign', doing: 'Assigning', done: (n) => `Assigned ${n}` },
  unassign: { label: 'Unassign', doing: 'Unassigning', done: (n) => `Unassigned ${n}` },
  draft: { label: 'Draft', doing: 'Converting to draft', done: (n) => `Converted ${n} to draft`, confirm: (n) => `Convert ${n} to draft` },
  ready: { label: 'Ready', doing: 'Marking ready', done: (n) => `Marked ${n} ready`, confirm: (n) => `Mark ${n} ready for review` },
  close: { label: 'Close', doing: 'Closing', done: (n) => `Closed ${n}`, confirm: (n) => `Close ${n}` },
  pin: { label: 'Pin', doing: 'Pinning', done: (n) => `Pinned ${n}` },
  unpin: { label: 'Unpin', doing: 'Unpinning', done: (n) => `Unpinned ${n}` },
};

/** The selected rows in table order, and the context of the app, from the last `renderBulk`. */
let rows = [];
let ctx = null;
/** The running action as `{action, done, total, stop}`, or null. */
let run = null;
/** The failures of the last action, as `[row, text]`. Only selected rows stay in it. */
let failures = [];
/** The keys of the selected rows that can have the message of a close that failed. A retry sends no message to them. */
const commented = new Set();

const path = (r) => `${r.repo}/${r.number}`;

/** Makes a close, a draft or a ready, with no read of the discussion. The stored row tells if it is done. */
async function setState(r, action, body = {}) {
  const data = await postJson(`api/review/${path(r)}/${action}?discussion=0`, body);
  ctx.replaceRow(data.row);
  const done = action === 'close' ? data.row.state !== 'open' : data.row.is_draft === (action === 'draft');
  // A close that fails after its comment gives an error and an open row.
  if (!done) throw new Error(data.error ?? 'GitHub did not change the PR.');
}

/** Makes each `[login, assigned]` change that the row needs. */
/**
 * Closes a PR with the message `body`, or with none if the PR can have it from a close that failed.
 * A close that fails after the send of its comment, or with no answer, can have commented.
 */
async function closeOne(r, body) {
  const key = rowKey(r);
  if (commented.has(key)) body = '';
  try {
    await setState(r, 'close', { body });
  } catch (e) {
    if (body.trim() && (e.status === undefined || e.status === 502)) commented.add(key);
    throw e;
  }
}

async function setAssignees(r, changes) {
  for (const [login, on] of changes) {
    if ((r.assignees ?? []).includes(login) === on) continue;
    r = await ctx.changeAssignee(r, login, on);
    ctx.replaceRow(r);
  }
}

async function setPinned(r, pinned) {
  ctx.replaceRow(await postJson(`api/user-state/${path(r)}`, { pinned }, 'PATCH'));
}

/**
 * Runs `write(row)` for each row of the plan, one after the other, until the end or a stop. The
 * toolbar then counts the result, and the bar lists the failures.
 */
async function start(action, plan, write) {
  const a = ACTIONS[action];
  run = { action, done: 0, total: plan.todo.length, stop: false };
  failures = [];
  const tried = new Set();
  draw();
  // The button that started the action is disabled now.
  stop.focus();
  for (const old of plan.todo) {
    if (run.stop) break;
    const key = rowKey(old);
    tried.add(key);
    try {
      await write(ctx.rowOf(key) ?? old);
    } catch (e) {
      failures = [...failures, [old, e.message]];
    }
    run.done++;
    draw();
  }
  const { done, total } = run;
  run = null;
  // Stop hides: the focus goes to a control that stays.
  const refocus = document.activeElement === stop;
  ctx.flash([`${a.done(`${done - failures.length} of ${plural(total, 'PR')}`)}.`,
    failures.length && `${failures.length} failed: see the list.`,
    done < total && `Stopped before ${total - done}.`, plan.text && `${plan.text}.`].filter(Boolean).join(' '));
  ctx.finish(tried, new Set(failures.map(([r]) => rowKey(r))));
  if (refocus) (root.hidden ? document.querySelector('thead input.sel') : clear).focus();
}

/** The box that confirms a draft or a ready, with the count of the rows that it changes. */
function confirmBox(anchor, action, plan) {
  const a = ACTIONS[action];
  const cancel = () => {
    closeReviewBox();
    anchor.focus();
  };
  const go = h('button', {
    class: 'primary',
    onclick: () => {
      cancel();
      start(action, plan, (r) => setState(r, action));
    },
  }, a.confirm(plural(plan.todo.length, 'PR')));
  openBox(anchor, h('div', { class: 'apop-title' }, a.confirm(plural(plan.todo.length, 'selected PR'))),
    plan.text && h('p', { class: 'muted' }, `${plan.text}.`),
    h('div', { class: 'editor-bar' }, h('span', { class: 'spacer' }), h('button', { onclick: cancel }, 'Cancel'), go));
  go.focus();
}

/** Opens the assignee picker for the selected rows. `on` adds the marked people, else removes the unmarked people. */
function pickAssignees(anchor, on) {
  const n = plural(rows.length, 'selected PR');
  // With `on`, nobody is marked at first; else each assignee of a selected row is.
  const assignees = on ? [] : [...new Set(rows.flatMap((r) => r.assignees ?? []))];
  const apply = (_, changes) => {
    const logins = changes.filter(([, x]) => x === on).map(([l]) => l);
    if (!logins.length) return;
    const action = on ? 'assign' : 'unassign';
    start(action, bulkPlan(rows, action, ctx, logins), (r) => setAssignees(r, logins.map((l) => [l, on])));
  };
  openAssign(anchor, { repo: rows[0].repo, number: on ? 'assign' : 'unassign', assignees }, { ...ctx, setAssignees: apply },
    on ? `Assign to the ${n}` : `Assignees of the ${n}: unmark a person to remove them`);
}

/** The bulk context of `closeBox`: the message of a bulk close is not a draft. */
const noDrafts = () => ({ ctx, draft: () => undefined, setDraft: () => {} });

/** What each button does with the selected rows. */
const ACT = {
  assign: (b) => pickAssignees(b, true),
  unassign: (b) => pickAssignees(b, false),
  draft: (b, plan) => confirmBox(b, 'draft', plan),
  ready: (b, plan) => confirmBox(b, 'ready', plan),
  close: (b, plan) => {
    const again = plan.todo.filter((r) => commented.has(rowKey(r))).length;
    closeBox(b, noDrafts(), {
      title: ACTIONS.close.confirm(plural(plan.todo.length, 'selected PR')), label: ACTIONS.close.confirm(plural(plan.todo.length, 'PR')),
      lines: [plan.text && h('p', { class: 'muted' }, `${plan.text}.`),
        h('ul', { class: 'bulk-targets' }, plan.todo.map((r) => h('li', null, `${rowKey(r)} ${r.title}`))),
        h('p', { class: 'muted' }, 'Each PR gets this comment before it closes.'),
        again > 0 && h('p', { class: 'muted' }, `${plural(again, 'PR')} can have the message of the last try: ${again === 1 ? 'it closes' : 'they close'} with no message.`)],
      send: (body) => void start('close', plan, (r) => closeOne(r, body)),
    });
  },
  pin: (b, plan) => start('pin', plan, (r) => setPinned(r, true)),
  unpin: (b, plan) => start('unpin', plan, (r) => setPinned(r, false)),
};

const count = h('span', { class: 'bulk-count' });
const clear = h('button', { onclick: () => ctx.clear() }, 'Clear');
const buttons = Object.entries(ACTIONS).map(([action, a]) => h('button', {
  'data-action': action,
  // The picker stays open at a press on its button, so that a second click applies it.
  'data-assign': action.endsWith('assign') ? '' : null,
  class: action === 'close' ? 'danger' : null,
  onclick: (e) => ACT[action](e.currentTarget, bulkPlan(rows, action, ctx)),
}, a.label));
const progress = h('span', { class: 'bulk-progress', role: 'status' });
const stop = h('button', { class: 'bulk-stop', onclick: () => { run.stop = true; draw(); } }, 'Stop');
const failed = h('div', { class: 'bulk-failed', role: 'alert' });
/** The failures that `failed` shows, so that it changes only when they change. */
let shown = null;
// The failures show above the actions, so that the actions stay in place at the bottom.
const bar = h('div', { class: 'bulk-bar', role: 'toolbar', 'aria-label': 'Bulk actions' }, failed,
  h('div', { class: 'bulk-row' }, count, clear, h('span', { class: 'bulk-actions' }, buttons), h('span', { class: 'spacer' }), progress, stop));
const root = document.getElementById('bulk');
root.append(bar);
// The table gets room below its last row for the bar.
new ResizeObserver(() => root.parentElement.style.setProperty('--bulk-room', `${bar.offsetHeight + 24}px`)).observe(bar);

/** True while an action runs. */
export const bulkBusy = () => !!run;

/** Shows the bar for the current rows and run. The elements stay, so the focus stays on them. */
function draw() {
  root.hidden = !rows.length && !run;
  count.textContent = `${rows.length} selected`;
  for (const b of buttons) {
    // Assign applies to each row until the people are known; unassign to each row with an assignee.
    const logins = b.dataset.action === 'unassign' ? rows.flatMap((r) => r.assignees ?? []) : [];
    const plan = b.dataset.action === 'assign' ? { todo: rows, text: null } : bulkPlan(rows, b.dataset.action, ctx, logins);
    b.disabled = !!run || !plan.todo.length;
    b.title = plan.text ? `${plan.text}.` : '';
  }
  clear.disabled = !!run;
  // Hidden, they keep their room, so that the other controls do not move.
  progress.classList.toggle('idle', !run);
  stop.classList.toggle('idle', !run);
  if (run) progress.textContent = `${ACTIONS[run.action].doing} ${run.done}/${run.total}`;
  stop.disabled = run?.stop;
  stop.textContent = run?.stop ? 'Stopping' : 'Stop';
  failed.hidden = !failures.length;
  if (shown === failures) return;
  shown = failures;
  failed.replaceChildren(h('div', { class: 'bad' }, `Failed, and still selected (${failures.length}):`),
    h('ul', null, failures.map(([r, text]) => h('li', { title: text }, h('b', null, `#${r.number} `), text))));
}

/** Shows the bar for the selected rows, in table order. `context` is the context of the app. */
export function renderBulk(selected, context) {
  rows = selected;
  ctx = context;
  const keys = new Set(rows.map(rowKey));
  if (failures.some(([r]) => !keys.has(rowKey(r)))) failures = failures.filter(([r]) => keys.has(rowKey(r)));
  for (const k of commented) if (!keys.has(k)) commented.delete(k);
  draw();
}
