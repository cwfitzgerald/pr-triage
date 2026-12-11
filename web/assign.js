// The assignee picker: a box with a text search over the people of the repository.

import { h, avatar, placeBox } from './dom.js';
import { assignOptions, rowKey } from './model.js';

const WIDTH = 280;
const pop = h('div', { class: 'apop', popover: 'manual' });
/** The open picker as `{key, apply, anchor}`, or null. */
let open = null;

export function closeAssign() {
  open = null;
  if (pop.matches(':popover-open')) pop.hidePopover();
}

// Escape, or a press outside the box and the buttons that open it, closes the picker without a change.
// After Escape the focus goes back to the button that opened the picker.
document.addEventListener('keydown', (e) => {
  if (!open || e.key !== 'Escape') return;
  e.preventDefault();
  const { anchor } = open;
  closeAssign();
  anchor.focus();
});
document.addEventListener('pointerdown', (e) => open && !pop.contains(e.target) && !e.target.closest('.assign-btn, [data-assign]') && closeAssign());

/**
 * Opens the picker for the row, below the anchor or above it, with the `title`. A click on a person
 * only marks the change. A second call for the same PR (a click on its assignees), or Enter in the
 * empty search field, closes the picker and gives the marked changes to `ctx.setAssignees`.
 */
export function openAssign(anchor, row, ctx, title = `Assignees of #${row.number}`) {
  if (open?.key === rowKey(row)) return void open.apply();
  // The people at the top of the list: the assignees, then each person that the user marked.
  const pinned = [...(row.assignees ?? [])];
  const want = new Set(pinned);
  const list = h('div', { class: 'apop-list' });
  const save = h('button', { class: 'primary', onclick: apply }, 'Apply');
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
    save.disabled = !changes().length;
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
    closeAssign();
    anchor.focus();
    if (changes().length) ctx.setAssignees(row, changes());
  }

  draw();
  (anchor.closest('dialog') ?? document.body).append(pop);
  pop.replaceChildren(h('div', { class: 'apop-title' }, title), search, list,
    h('div', { class: 'editor-bar' }, h('span', { class: 'spacer' }),
      h('button', { onclick: () => { closeAssign(); anchor.focus(); } }, 'Cancel'), save));
  if (!pop.matches(':popover-open')) pop.showPopover();
  open = { key: rowKey(row), apply, anchor };
  placeBox(pop, anchor, { width: WIDTH, need: 260 });
  search.focus();
}
