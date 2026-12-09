// The assignee picker: a box with a text search over the people of the repository.

import { h, avatar } from './dom.js';
import { assignOptions } from './model.js';

const WIDTH = 280;
const pop = h('div', { class: 'apop', popover: 'auto' });
document.body.append(pop);

/**
 * Opens the picker for the row, below the anchor or above it. A click on a person assigns or
 * removes that person on GitHub with `ctx.setAssignee`, and the picker stays open.
 */
export function openAssign(anchor, row, ctx) {
  const list = h('div', { class: 'apop-list' });
  const status = h('p', { class: 'bad' });
  const search = h('input', {
    type: 'search', placeholder: 'Find a person or type a login', 'aria-label': 'Find a person',
    oninput: draw,
    // With no text, the first row is an assigned person, and Enter must not remove that person.
    onkeydown: (e) => e.key === 'Enter' && search.value.trim() && list.querySelector('button')?.click(),
  });

  let busy = false;
  async function toggle(option) {
    if (busy) return;
    busy = true;
    status.textContent = '';
    list.inert = true;
    try {
      row = await ctx.setAssignee(row, option.login, !option.assigned);
      search.value = '';
    } catch (e) {
      status.textContent = e.message;
    }
    busy = false;
    list.inert = false;
    draw();
    search.focus();
  }

  function draw() {
    const options = assignOptions(row.assignees ?? [], ctx.permissions?.[row.repo] ?? {}, search.value, ctx.me);
    list.replaceChildren(...options.map((o) => h('button', { class: 'aopt', 'aria-pressed': String(o.assigned), onclick: () => toggle(o) },
      h('span', { class: 'acheck' }, o.assigned && '✓'),
      // A typed login changes at each key, so it gets no picture request.
      o.other ? h('span', { class: 'av av-ph', 'aria-hidden': 'true' }, '@') : avatar(o.login), h('span', { class: 'login' }, o.login),
      h('span', { class: 'muted' }, o.other ? 'assign this login' : o.tier))));
    if (!options.length) list.append(h('p', { class: 'muted' }, 'Type a login to assign a person.'));
  }

  draw();
  pop.replaceChildren(h('div', { class: 'apop-title' }, `Assignees of #${row.number}`), search, status, list);
  pop.showPopover();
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
