// The assignee picker: a box with a text search over the people of the repository.

import { h, avatar } from './dom.js';
import { assignOptions, rowKey } from './model.js';

const WIDTH = 280;
const pop = h('div', { class: 'apop', popover: 'manual' });
document.body.append(pop);
/** The open picker as `{key, apply}`, or null. */
let open = null;

function close() {
  open = null;
  if (pop.matches(':popover-open')) pop.hidePopover();
}

// Escape, or a press outside the box and the assignee buttons, closes the picker without a change.
document.addEventListener('keydown', (e) => open && e.key === 'Escape' && close());
document.addEventListener('pointerdown', (e) => open && !pop.contains(e.target) && !e.target.closest('.assign-btn') && close());

/**
 * Opens the picker for the row, below the anchor or above it. A click on a person only marks the
 * change. A second call for the same PR (a click on its assignees), or Enter in the empty search field,
 * closes the picker and gives the marked changes to `ctx.setAssignees`.
 */
export function openAssign(anchor, row, ctx) {
  if (open?.key === rowKey(row)) return void open.apply();
  // The people at the top of the list: the assignees, then each person that the user marked.
  const pinned = [...(row.assignees ?? [])];
  const want = new Set(pinned);
  const list = h('div', { class: 'apop-list' });
  const search = h('input', {
    type: 'search', placeholder: 'Find a person or type a login', 'aria-label': 'Find a person',
    oninput: draw,
    // Enter marks the first person for the typed text. With no text, it applies the marked changes.
    onkeydown: (e) => e.key === 'Enter' && (search.value.trim() ? list.querySelector('button')?.click() : apply()),
  });
  const changes = () => {
    const now = row.assignees ?? [];
    return [...[...want].filter((l) => !now.includes(l)).map((l) => [l, true]), ...now.filter((l) => !want.has(l)).map((l) => [l, false])];
  };

  function toggle(login) {
    if (!want.delete(login)) want.add(login);
    if (!pinned.includes(login)) pinned.push(login);
    search.value = '';
    draw();
    search.focus();
  }

  function draw() {
    const options = assignOptions(pinned, ctx.permissions?.[row.repo] ?? {}, search.value, ctx.me);
    list.replaceChildren(...options.map((o) => h('button', { class: 'aopt', 'aria-pressed': String(want.has(o.login)), onclick: () => toggle(o.login) },
      h('span', { class: 'acheck' }, want.has(o.login) && '✓'),
      // A typed login changes at each key, so it gets no picture request.
      o.other ? h('span', { class: 'av av-ph', 'aria-hidden': 'true' }, '@') : avatar(o.login),
      h('span', { class: 'login' }, o.login),
      h('span', { class: 'muted' }, o.other ? 'assign this login' : o.tier))));
    if (!options.length) list.append(h('p', { class: 'muted' }, 'Type a login to assign a person.'));
  }

  function apply() {
    close();
    if (changes().length) ctx.setAssignees(row, changes());
  }

  draw();
  pop.replaceChildren(h('div', { class: 'apop-title' }, `Assignees of #${row.number}`), search, list);
  if (!pop.matches(':popover-open')) pop.showPopover();
  open = { key: rowKey(row), apply };
  const a = anchor.getBoundingClientRect();
  const below = window.innerHeight - a.bottom;
  const up = below < 260 && a.top > below;
  Object.assign(pop.style, {
    width: `${WIDTH}px`,
    left: `${Math.max(8, Math.min(a.left, window.innerWidth - WIDTH - 8))}px`,
    top: up ? 'auto' : `${a.bottom + 2}px`,
    bottom: up ? `${window.innerHeight - a.top + 2}px` : 'auto',
    maxHeight: `${Math.max(120, (up ? a.top : below) - 12)}px`,
  });
  search.focus();
}
