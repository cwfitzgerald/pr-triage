// The review of the user in the side panel: the drafts and the text editors of the review writes,
// and the Review and Approve now boxes of the panel header.

import { h, placeBox, postJson } from './dom.js';
import { plural } from './model.js';

const DRAFTS_KEY = 'pr-triage.drafts';

/**
 * The text of each editor that did not send, by PR and editor key, as `{text, at, target?, event?}`.
 * `target` is the place of a new thread, and `event` the verdict of the Review box. The browser
 * keeps them.
 */
const drafts = new Map(Object.entries((() => {
  try {
    return JSON.parse(localStorage.getItem(DRAFTS_KEY)) ?? {};
  } catch {
    return {};
  }
})()));

/**
 * The review state of the PR in the panel: the row, the newest discussion response in `data`,
 * and the head of the diff that the diff tab shows in `head`. `show(data)` shows a discussion
 * response. The panel and the tabs add the hooks `reread`, `refresh`, `onThreads`, `onDrafts`,
 * `compose`, `openDraft` and `closeBoxes`.
 */
export function makeReview(row, ctx, show) {
  const id = (key) => `${row.repo}#${row.number}:${key}`;
  // Each discussion read and write takes a number when it starts; only a newer result than the shown one shows.
  let seq = 0;
  let shown = 0;
  const rv = {
    row, ctx, data: null, head: null,
    draft: (key) => drafts.get(id(key)),
    /** Stores the text of an editor with `info`, or removes the draft if the text is empty. */
    setDraft(key, text, info = {}) {
      const had = drafts.has(id(key));
      if (text) drafts.set(id(key), { ...drafts.get(id(key)), ...info, text, at: new Date().toISOString() });
      else drafts.delete(id(key));
      localStorage.setItem(DRAFTS_KEY, JSON.stringify(Object.fromEntries(drafts)));
      // A draft of a new thread shows in the discussion and on its line.
      if (key.startsWith('new:') && had !== drafts.has(id(key))) rv.onDrafts?.();
    },
    /** The drafts of the PR whose key starts with `prefix`, as `[key, draft]`. */
    drafts: (prefix) => [...drafts].filter(([k]) => k.startsWith(id(prefix))).map(([k, d]) => [k.slice(id('').length), d]),
    /** Moves the draft of `from` to `to` with `info`, if `to` has none. */
    moveDraft(from, to, info) {
      const d = rv.draft(from);
      if (!d || rv.draft(to)) return;
      rv.setDraft(from, '');
      rv.setDraft(to, d.text, { ...d, ...info });
    },
    /** A function that shows a discussion response if no newer one shows. Call it when the read starts. */
    begin() {
      const n = ++seq;
      return (data) => {
        if (n <= shown) return;
        shown = n;
        show(data);
      };
    },
    /** The head of the diff that the user read, else the head of the row. */
    headSha: () => rv.head ?? rv.row.head_sha,
    /** The pending review that the panel shows, for the check of the server. */
    pendingRef: () => (rv.data?.pending ? { id: rv.data.pending.id, comments: rv.data.pending.comments } : null),
    /**
     * Makes a review write and shows the new discussion. It throws the error text of the server.
     * After a refusal of a submit or a discard, the discussion is read again, so that the panel shows
     * the state of GitHub.
     */
    async post(action, body) {
      const apply = rv.begin();
      let data;
      try {
        data = await postJson(`api/review/${row.repo}/${row.number}/${action}`, body);
      } catch (e) {
        if (e.status === 422 && (action === 'submit' || action === 'discard')) rv.reread?.();
        throw e;
      }
      ctx.replaceRow(data.row);
      if (data.discussion) apply(data.discussion);
      else rv.reread?.();
      return data;
    },
  };
  return rv;
}

/** The pending review of the user if it is of an older commit than the head of the row, else null. */
function stalePending(rv) {
  const p = rv.data?.pending;
  return p?.commit && p.commit !== rv.row.head_sha ? p : null;
}

const staleText = (p) => `Your pending review (${plural(p.comments, 'comment')}) is of an older commit, ${p.commit.slice(0, 7)}. To approve, first submit it as a comment or discard it.`;

/**
 * Runs the write `fn` with the controls of `box` (a fieldset) disabled. The `error` of a response
 * shows in the toolbar: the write is done.
 */
async function write(rv, box, fn) {
  box.disabled = true;
  try {
    const out = await fn();
    if (out?.error) rv.ctx.flash(out.error);
    return out;
  } finally {
    box.disabled = false;
  }
}

/** Shows an error in `line` if `el` shows, else in the toolbar. */
function report(rv, el, line, message) {
  if (el.checkVisibility()) line.textContent = message;
  else rv.ctx.flash(message);
}

/**
 * A text field with buttons. `send(text)` makes the write. While a write runs, the controls of the
 * editor, or of `el.box`, are disabled. A thrown error shows below the field with the text
 * kept. After a write, `close` closes the editor and `back` puts the focus back to the control that
 * opened it; Cancel and Escape do the same. Cmd/Ctrl+Enter sends. The text stays in the drafts,
 * with `info()`, until a send succeeds. With `empty`, an empty text sends. With `blocked`, the send
 * buttons are disabled. `el.box` can name a fieldset that holds the editor.
 */
export function editor(rv, key, opts) {
  const { label, send, close, back, initial = '', placeholder = '', rows = 4, extra = [], empty = false, blocked = false, info = () => ({}) } = opts;
  const area = h('textarea', { rows, placeholder, value: rv.draft(key)?.text ?? initial, 'aria-label': placeholder || label });
  const error = h('div', { class: 'bad editor-error', role: 'alert' });
  const finish = () => {
    close();
    back?.();
  };
  const el = h('fieldset', { class: 'editor' });
  const box = () => el.box ?? el;
  /**
   * Runs the write `fn(text)`: one at a time. With `keep`, the text is not the content of the write:
   * it is not needed and stays. `done` runs after a write that succeeds.
   */
  const run = async (fn, keep = false, done = finish) => {
    if (box().disabled) return;
    if (!keep && !empty && !area.value.trim()) return area.focus();
    error.textContent = '';
    const text = area.value;
    // The write shows the new discussion before it returns, and that must not open the draft again.
    if (!keep) rv.setDraft(key, '');
    try {
      await write(rv, box(), () => fn(text));
    } catch (e) {
      if (!keep && text !== initial) rv.setDraft(key, text, info());
      report(rv, el, error, e.message);
      area.focus();
      return;
    }
    if (!keep) area.value = '';
    done();
  };
  const button = (text, fn, cls) => h('button', { class: cls, disabled: blocked, onclick: () => run(fn) }, text);
  area.addEventListener('input', () => rv.setDraft(key, area.value !== initial ? area.value : '', info()));
  area.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) blocked || run(send);
    else if (e.key === 'Escape') {
      e.preventDefault();
      finish();
    }
  });
  el.append(area, error,
    h('div', { class: 'editor-bar' },
      extra.map((x) => (Array.isArray(x) ? button(...x) : x)),
      h('span', { class: 'spacer' }),
      h('button', { onclick: finish, title: 'Close (Esc). The text stays.' }, 'Cancel'),
      button(label, send, 'primary')));
  el.area = area;
  el.error = error;
  el.run = run;
  return el;
}

const pop = h('div', { class: 'apop rpop', popover: 'auto' });
document.body.append(pop);
pop.addEventListener('toggle', (e) => {
  if (e.newState !== 'closed' || !pop.anchor) return;
  pop.anchor.setAttribute('aria-expanded', 'false');
  pop.anchor = null;
});

/** Shows the nodes in a box below the anchor or above it, inside the panel, and focuses the first field. */
function openBox(anchor, ...nodes) {
  const box = h('fieldset', { class: 'box' }, ...nodes);
  pop.replaceChildren(box);
  if (!pop.matches(':popover-open')) pop.showPopover();
  pop.anchor?.setAttribute('aria-expanded', 'false');
  pop.anchor = anchor;
  anchor.setAttribute('aria-expanded', 'true');
  placeBox(pop, anchor, { width: 420, align: 'right', need: 300, within: document.getElementById('panel').getBoundingClientRect() });
  (pop.querySelector('textarea:not(:disabled)') ?? pop.querySelector('button:not(:disabled)'))?.focus();
  return box;
}

/** Closes the Review or Approve box. */
export function closeReviewBox() {
  if (pop.matches(':popover-open')) pop.hidePopover();
}

/** Closes the box if it still shows `el`, and focuses the anchor. */
function closeWith(el, anchor) {
  if (!pop.contains(el)) return;
  closeReviewBox();
  anchor.focus();
}

/** The box to submit the pending review, or to make a review, with a body and a verdict. */
function reviewBox(anchor, rv) {
  const pending = rv.data?.pending;
  const stale = stalePending(rv);
  const own = rv.row.author === rv.ctx.me;
  const verdict = rv.draft('review')?.event ?? 'COMMENT';
  const events = [['COMMENT', 'Comment'], ['APPROVE', 'Approve'], ['REQUEST_CHANGES', 'Request changes']];
  // GitHub refuses an approval or a change request on a PR of its author.
  const choice = own ? h('p', { class: 'muted' }, 'This is your PR: the review is a comment.')
    : h('fieldset', { class: 'rchoice' }, h('legend', null, 'Verdict'),
      events.map(([value, text]) => h('label', { title: value === 'APPROVE' && stale ? staleText(stale) : null },
        h('input', {
          type: 'radio', name: `event-${rv.row.number}`, value, checked: value === verdict && !(value === 'APPROVE' && stale),
          disabled: value === 'APPROVE' && stale, onchange: () => rv.setDraft('review', ed.area.value, { event: value }),
        }), ` ${text}`)));
  const event = () => choice.querySelector('input:checked')?.value ?? 'COMMENT';
  const ed = editor(rv, 'review', {
    label: 'Submit review', placeholder: 'Review summary', rows: 5, empty: true,
    close: () => closeWith(ed, anchor), info: () => ({ event: event() }),
    send: (body) => {
      // GitHub needs a body for a comment or a change request that has no inline comment.
      if (!body.trim() && event() !== 'APPROVE' && !pending?.comments) throw new Error('Write a summary, or add inline comments first.');
      return rv.post('submit', { event: event(), body, head: rv.headSha(), pending: rv.pendingRef() });
    },
    extra: [pending && h('button', { class: 'danger', onclick: () => discard(rv) && ed.run(() => rv.post('discard', { pending: rv.pendingRef() }), true) }, 'Discard pending comments')],
  });
  ed.box = openBox(anchor,
    h('div', { class: 'apop-title' }, `Review of #${rv.row.number}`),
    stale && h('p', { class: 'notice' }, staleText(stale)),
    h('p', { class: 'muted' }, pending?.comments ? `The review publishes your ${plural(pending.comments, 'pending comment')}.` : 'You have no pending comments.'),
    choice, ed);
}

/** Asks the user to confirm the discard of the pending review. */
const discard = (rv) => confirm(`Delete your pending review with ${plural(rv.data.pending.comments, 'comment')}? This cannot be undone.`);

/** True if the user approved the PR. */
const approved = (rv) => (rv.row.approvals ?? []).some((a) => a.login === rv.ctx.me);

/**
 * The box to approve at once, with an optional message, and to queue the PR for merge. After an
 * approval of the user, the box only queues the PR.
 */
function approveBox(anchor, rv) {
  const pending = rv.data?.pending;
  const stale = stalePending(rv);
  const command = rv.ctx.queueCommand(rv.row.repo);
  const close = () => closeWith(ed ?? box, anchor);
  let ed = null;
  let box = null;
  if (approved(rv)) {
    const error = h('div', { class: 'bad editor-error', role: 'alert' });
    const queue = async () => {
      if (box.disabled) return;
      error.textContent = '';
      try {
        await write(rv, box, () => rv.post('queue', { head: rv.headSha() }));
      } catch (e) {
        return report(rv, box, error, e.message);
      }
      close();
    };
    box = openBox(anchor,
      h('div', { class: 'apop-title' }, `#${rv.row.number} is approved`),
      h('p', { class: 'muted' }, `You approved this PR. Queue for merge adds the comment “${command}”.`), error,
      h('div', { class: 'editor-bar' }, h('span', { class: 'spacer' }),
        h('button', { onclick: close }, 'Cancel'), h('button', { class: 'primary', onclick: queue }, 'Queue for merge')));
    return;
  }
  // The approval needs the head of the diff, so that the server can check it.
  const approve = (queue) => (body) => rv.post('submit', { event: 'APPROVE', body, head: rv.headSha(), pending: rv.pendingRef(), ...(queue && { queue }) });
  ed = editor(rv, 'approve', {
    label: 'Approve', placeholder: 'Message (optional)', rows: 3, empty: true, close, blocked: !!stale,
    send: approve(false),
    extra: command ? [['Approve and queue for merge', approve(true)]] : [],
  });
  // A way out of a pending review of an older commit, in place: the box shows the new state after it.
  const again = () => pop.contains(ed) && approveBox(anchor, rv);
  const out = (text, fn, cls) => h('button', { class: cls, onclick: () => fn() }, text);
  ed.box = openBox(anchor,
    h('div', { class: 'apop-title' }, `Approve #${rv.row.number}`),
    stale && h('div', { class: 'notice' }, h('p', null, staleText(stale)),
      out('Submit as comment', () => ed.run(() => rv.post('submit', { event: 'COMMENT', body: '', head: rv.headSha(), pending: rv.pendingRef() }), true, again)),
      ' ', out('Discard', () => discard(rv) && ed.run(() => rv.post('discard', { pending: rv.pendingRef() }), true, again), 'danger')),
    !stale && pending?.comments > 0 && h('p', null, `The approval also publishes your ${plural(pending.comments, 'pending comment')}.`),
    command && h('p', { class: 'muted' }, `Queue for merge adds the comment “${command}”.`),
    ed);
}

/**
 * The Review and Approve now buttons of the panel header. `rv.refresh()` shows a new state of the
 * row and of the discussion on them. A closed PR has neither, and a PR of the user has no Approve now.
 */
export function reviewButtons(rv) {
  // The press that closes the box of a button must not open it again.
  let wasOpen = false;
  const opener = (open, attrs, ...children) => h('button', {
    ...attrs, 'aria-haspopup': 'dialog', 'aria-expanded': 'false',
    onpointerdown: (e) => { wasOpen = pop.anchor === e.currentTarget; },
    onclick: (e) => {
      const b = e.currentTarget;
      if (wasOpen || pop.anchor === b) closeReviewBox();
      else open(b, rv);
      wasOpen = false;
    },
  }, ...children);
  const count = h('span', { class: 'rcount' });
  const review = opener(reviewBox, null, 'Review', count);
  const approve = opener(approveBox);
  rv.refresh = () => {
    const { row, ctx } = rv;
    const n = rv.data?.pending?.comments ?? 0;
    const stale = stalePending(rv);
    const yes = approved(rv);
    const command = ctx.queueCommand(row.repo);
    review.hidden = row.state !== 'open';
    review.title = stale ? staleText(stale) : 'Submit your review';
    count.hidden = n === 0;
    count.textContent = String(n);
    count.classList.toggle('stale', !!stale);
    count.title = plural(n, 'pending comment');
    approve.hidden = row.state !== 'open' || row.author === ctx.me;
    approve.textContent = yes ? 'Approved ✓' : 'Approve now';
    approve.classList.toggle('approved', yes);
    approve.disabled = yes && !command;
    approve.title = !yes ? 'Approve this PR' : command ? 'You approved this PR. Queue it for merge.' : 'You approved this PR.';
  };
  rv.refresh();
  return h('span', { class: 'panel-review' }, review, approve);
}
