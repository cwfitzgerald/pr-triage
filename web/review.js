// The review of the user in the side panel: the text editors of the review writes, and the
// Review and Approve now boxes of the panel header.

import { h } from './dom.js';

/** The text of each editor that did not send, by PR and editor key. A closed editor keeps it. */
const drafts = new Map();

/**
 * The review state of the PR in the panel: the row, the newest discussion response in `data`,
 * and the head of the diff that the diff tab shows in `head`. `post(action, body)` makes a review
 * write and then gives the new discussion to `show`; it throws the error text of the server.
 */
export function makeReview(row, ctx, show) {
  const rv = {
    row, ctx, data: null, head: null,
    draft: (key) => `${row.repo}#${row.number}:${key}`,
    hasDraft: (key) => drafts.has(rv.draft(key)),
    /** Moves the draft of `from` to `to`, if `to` has none. */
    moveDraft(from, to) {
      const text = drafts.get(rv.draft(from));
      if (text == null || drafts.has(rv.draft(to))) return;
      drafts.set(rv.draft(to), text);
      drafts.delete(rv.draft(from));
    },
    async post(action, body) {
      const res = await fetch(`api/review/${row.repo}/${row.number}/${action}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
      });
      const text = await res.text();
      let data = null;
      try {
        data = JSON.parse(text);
      } catch {
        // An error from outside the route is plain text.
      }
      if (!res.ok || !data) throw new Error(data?.error ?? (text.slice(0, 200) || res.statusText));
      rv.row = data.row;
      ctx.replaceRow(data.row);
      if (data.discussion) show(data.discussion);
      return data;
    },
  };
  return rv;
}

/**
 * A text field with buttons. `send(text)` makes the write; while it runs, the controls are
 * disabled. A thrown error shows below the field with the text kept; the `error` of a response
 * that `send` returns shows there too, after the write. Cmd/Ctrl+Enter sends and Escape calls
 * `cancel`. The text stays in the drafts until a send succeeds. With `empty`, an empty text sends.
 */
export function editor(rv, key, { label, send, cancel, initial = '', placeholder = '', rows = 4, extra = [], empty = false }) {
  const id = rv.draft(key);
  const area = h('textarea', { rows, placeholder, value: drafts.get(id) ?? initial, 'aria-label': placeholder || label });
  const error = h('p', { class: 'bad', role: 'alert' });
  const buttons = [];
  const run = async (fn) => {
    if (!empty && !area.value.trim()) return area.focus();
    for (const el of [area, ...buttons]) el.disabled = true;
    error.textContent = '';
    const text = area.value;
    // The write shows the new discussion before it returns, and that must not restore the draft.
    drafts.delete(id);
    try {
      const out = await fn(text);
      area.value = '';
      if (out?.error) error.textContent = out.error;
    } catch (e) {
      if (text !== initial) drafts.set(id, text);
      error.textContent = e.message;
    }
    for (const el of [area, ...buttons]) el.disabled = false;
  };
  const button = (text, fn, cls) => {
    const b = h('button', { class: cls, onclick: () => run(fn) }, text);
    buttons.push(b);
    return b;
  };
  area.addEventListener('input', () => (area.value && area.value !== initial ? drafts.set(id, area.value) : drafts.delete(id)));
  area.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) run(send);
    else if (e.key === 'Escape' && cancel) {
      e.preventDefault();
      cancel();
    }
  });
  const el = h('div', { class: 'editor' }, area, error,
    h('div', { class: 'editor-bar' },
      extra.map((x) => (Array.isArray(x) ? button(...x) : x)),
      h('span', { class: 'spacer' }),
      cancel && h('button', { onclick: cancel, title: 'Close (Esc). The text stays.' }, 'Cancel'),
      button(label, send, 'primary')));
  el.area = area;
  el.error = error;
  return el;
}

const pop = h('div', { class: 'apop rpop', popover: 'auto' });
document.body.append(pop);

/** Shows `nodes` in a box below the anchor or above it, at its right edge, and focuses the text field. */
function openBox(anchor, ...nodes) {
  pop.replaceChildren(...nodes);
  pop.showPopover();
  const width = Math.min(420, window.innerWidth - 16);
  const a = anchor.getBoundingClientRect();
  const below = window.innerHeight - a.bottom;
  const up = below < 300 && a.top > below;
  Object.assign(pop.style, {
    width: `${width}px`,
    left: `${Math.max(8, Math.min(a.right, window.innerWidth - 8) - width)}px`,
    top: up ? 'auto' : `${a.bottom + 2}px`,
    bottom: up ? `${window.innerHeight - a.top + 2}px` : 'auto',
    maxHeight: `${Math.max(160, (up ? a.top : below) - 12)}px`,
  });
  pop.querySelector('textarea')?.focus();
}

const close = () => pop.hidePopover();
/** Closes the box after a write with no error, and gives the response to the editor. */
const closeAfter = (data) => {
  if (!data.error) close();
  return data;
};
/** The head of the diff that the user read, if the diff tab has it, so that the server can check it. */
const head = (rv) => (rv.head ? { head: rv.head } : {});
const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;

/** The box to submit the pending review, or to make a review, with a body and a verdict. */
function reviewBox(anchor, rv, own) {
  const pending = rv.data?.pending;
  // GitHub refuses an approval or a change request on a PR of its author.
  const events = own ? [['COMMENT', 'Comment']] : [['COMMENT', 'Comment'], ['APPROVE', 'Approve'], ['REQUEST_CHANGES', 'Request changes']];
  const name = `event-${rv.row.number}`;
  const choice = h('div', { class: 'rchoice' }, events.map(([value, text], k) => h('label', null, h('input', { type: 'radio', name, value, checked: k === 0 }), ` ${text}`)));
  const event = () => choice.querySelector('input:checked').value;
  const ed = editor(rv, 'review', {
    label: 'Submit review', placeholder: 'Review summary', rows: 5, empty: true, cancel: close,
    send: async (body) => {
      // GitHub needs a body for a comment or a change request that has no inline comment.
      if (!body.trim() && event() !== 'APPROVE' && !pending?.comments) throw new Error('Write a summary, or add inline comments first.');
      return closeAfter(await rv.post('submit', { event: event(), body, ...head(rv) }));
    },
    extra: [pending && h('button', { class: 'danger', onclick: discard }, 'Discard pending comments')],
  });
  async function discard() {
    if (!confirm(`Delete your pending review with ${plural(pending.comments, 'comment')}? This cannot be undone.`)) return;
    try {
      const data = await rv.post('discard', {});
      if (data.error) ed.error.textContent = data.error;
      else close();
    } catch (e) {
      ed.error.textContent = e.message;
    }
  }
  openBox(anchor,
    h('div', { class: 'apop-title' }, `Review of #${rv.row.number}`),
    h('p', { class: 'muted' }, pending?.comments ? `The review publishes your ${plural(pending.comments, 'pending comment')}.` : 'You have no pending comments.'),
    choice, ed);
}

/** The box to approve at once, with an optional message, and to queue the PR for merge. */
function approveBox(anchor, rv) {
  const pending = rv.data?.pending;
  const command = rv.ctx.queueCommand(rv.row.repo);
  // If only the queue command fails, the approval is on GitHub: the box stays and tells so.
  const approve = (queue) => async (body) => closeAfter(await rv.post('submit', { event: 'APPROVE', body, ...head(rv), ...(queue && { queue }) }));
  const ed = editor(rv, 'approve', {
    label: 'Approve', placeholder: 'Message (optional)', rows: 3, empty: true, cancel: close,
    send: approve(false),
    extra: command ? [['Approve and queue for merge', approve(true)]] : [],
  });
  openBox(anchor,
    h('div', { class: 'apop-title' }, `Approve #${rv.row.number}`),
    pending?.comments > 0 && h('p', null, `The approval also publishes your ${plural(pending.comments, 'pending comment')}.`),
    command && h('p', { class: 'muted' }, `Queue for merge adds the comment “${command}”.`),
    ed);
}

/** The Review and Approve now buttons of the panel header. */
export function reviewButtons(rv) {
  const { row, ctx } = rv;
  const own = row.author === ctx.me;
  const n = rv.data?.pending?.comments ?? 0;
  const approved = (row.approvals ?? []).some((a) => a.login === ctx.me);
  return h('span', { class: 'panel-review' },
    h('button', { title: 'Submit your review', onclick: (e) => reviewBox(e.currentTarget, rv, own) },
      'Review', n > 0 && h('span', { class: 'rcount', title: plural(n, 'pending comment') }, String(n))),
    !own && h('button', { class: approved ? 'approved' : null, title: approved ? 'You approved this PR. Approve again.' : 'Approve this PR', onclick: (e) => approveBox(e.currentTarget, rv) },
      approved ? 'Approved ✓' : 'Approve now'));
}
