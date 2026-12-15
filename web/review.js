// The review of the user in the review dialog: the drafts and the text editors of the review writes,
// and the Close, Review and Approve boxes of the panel header.

import { h, markdown, placeBox, postJson } from './dom.js';
import { plural, myApproval, skipReason, draftMatches } from './model.js';

/** The draft writes that wait, by URL and key. At `pagehide` they go at once. */
const waiting = new Map();
addEventListener('pagehide', () => {
  for (const send of [...waiting.values()]) send(true);
});

/**
 * The review state of the PR in the panel: the row, the newest discussion response in `data`,
 * the head of the diff that the diff tab shows in `head`, and `busy` while a read after a write
 * runs. `show(data)` shows a discussion response. The panel and the tabs add the hooks `reread`,
 * `refresh`, `onThreads`, `onDrafts`, `compose`, `openDraft` and `closeBoxes`.
 */
export function makeReview(row, ctx, show) {
  const url = `api/drafts/${row.repo}/${row.number}`;
  /**
   * The text of each editor that did not send, by editor key, as `{text, at, target?, event?, notes?}`.
   * `target` is the place of a new thread, `event` the verdict of the Review box, and `notes` the
   * AI queue. The server keeps them; a change goes to it 500 ms after the last edit of its key.
   */
  let stored = {};
  // A failed read makes each change a refusal, so that no write replaces a draft that did not load.
  let failed = false;
  // Each discussion read and write takes a number when it starts; only a newer result than the shown one shows.
  let seq = 0;
  let shown = 0;
  const rv = {
    row, ctx, data: null, head: null, busy: false,
    /** The read of the drafts, after the writes of the PR that wait. The panel shows drafts after it. */
    loaded: Promise.all([...waiting].filter(([id]) => id.startsWith(`${url} `)).map(([, send]) => send(false)))
      .then(() => fetch(url)).then(async (res) => {
        const data = await res.json();
        if (!res.ok) throw new Error(data.error);
        stored = data.drafts;
      }).catch((e) => {
        failed = true;
        ctx.flash(`The drafts did not load: ${e.message}`);
      }),
    draft: (key) => stored[key],
    /**
     * Stores the text of an editor with `info`. An empty text removes the draft, unless `info`
     * has a verdict or notes: the Review box and the AI queue keep them.
     */
    setDraft(key, text, info = {}) {
      if (failed) return ctx.flash('The drafts did not load, so changes are not saved. Open the PR again.');
      const had = key in stored;
      if (text || info.event || info.notes?.length) stored[key] = { ...stored[key], ...info, text, at: new Date().toISOString() };
      else if (had) delete stored[key];
      else return;
      const id = `${url} ${key}`;
      clearTimeout(waiting.get(id)?.timer);
      const send = (keepalive) => {
        clearTimeout(send.timer);
        waiting.delete(id);
        return fetch(url, { method: 'PUT', keepalive, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ key, draft: stored[key] ?? null }) })
          .then((res) => { if (!res.ok) throw new Error(res.statusText); })
          .catch((e) => {
            ctx.flash(`The draft was not saved: ${e.message}`);
            // The write is sent again until it succeeds, unless a newer write of the key waits.
            if (!waiting.has(id)) waiting.set(id, Object.assign(send, { timer: setTimeout(send, 5000, false) }));
          });
      };
      const timer = setTimeout(send, 500, false);
      waiting.set(id, Object.assign(send, { timer }));
      // A draft of a new thread shows in the discussion and on its lines.
      if (key.startsWith('new:') && had !== key in stored) rv.onDrafts?.();
    },
    /** The drafts of the PR whose key starts with `prefix`, as `[key, draft]`. */
    drafts: (prefix) => Object.entries(stored).filter(([k]) => k.startsWith(prefix)),
    /** Moves the draft of `from` to `to` with `info`, if `to` has none. */
    moveDraft(from, to, info) {
      const d = rv.draft(from);
      if (!d || rv.draft(to)) return;
      rv.setDraft(from, '');
      rv.setDraft(to, d.text, { ...d, ...info });
    },
    /**
     * A function that shows a discussion response if no newer one shows. Call it when the read
     * starts. The response of a `read` closes the Review or Approve box, which shows the state that
     * it opened with.
     */
    begin(read = false) {
      const n = ++seq;
      return (data) => {
        if (n <= shown) return;
        shown = n;
        if (read) closeForNewState(ctx);
        show(data);
      };
    },
    /**
     * Reads the discussion from GitHub. The review buttons are disabled until the read ends; then
     * the focus goes to `anchor`, the button of the box, if no shown element has it.
     */
    async recheck(anchor = pop.anchor) {
      rv.busy = true;
      rv.refresh?.();
      try {
        await rv.reread?.();
      } finally {
        rv.busy = false;
        rv.refresh?.();
        const el = document.activeElement;
        if (el === document.body || !el.checkVisibility()) anchor?.focus();
      }
    },
    /** The head of the diff that the user read, else the head of the row. */
    headSha: () => rv.head ?? rv.row.head_sha,
    /** The pending review that the panel shows, for the check of the server. */
    pendingRef: () => (rv.data?.pending ? { id: rv.data.pending.id, comments: rv.data.pending.comments, snapshot: rv.data.pending.snapshot ?? null } : null),
    /**
     * Makes a review write and shows the new discussion. It throws the error text of the server.
     * After a refusal of a submit or a discard, the discussion is read again, so that the panel shows
     * the state of GitHub. A submit or a queue with an unknown or partial result closes the box,
     * shows the text in the toolbar and reads the discussion again.
     */
    async post(action, body) {
      if (action === 'thread' || (action === 'inline' && !body.thread)) {
        if (!draftMatches(body, rv.revision) || body.head !== rv.row.head_sha) {
          throw new Error('The diff changed. Copy this draft into a new comment on the current diff.');
        }
        if (!rv.row.base_sha) throw new Error('Refresh the PR before you comment.');
        const { merge_base, ...thread } = body;
        body = { ...thread, base: rv.row.base_sha };
      }
      const apply = rv.begin();
      const verdict = action === 'submit' || action === 'queue';
      let data;
      try {
        data = await postJson(`api/review/${row.repo}/${row.number}/${action}`, body);
      } catch (e) {
        if (e.status === 502 && verdict) unknown(rv, e.message);
        else if (e.status === 422 && (action === 'submit' || action === 'discard')) rv.recheck();
        throw e;
      }
      ctx.replaceRow(data.row);
      if (data.discussion) apply(data.discussion);
      if (data.error && verdict) unknown(rv, data.error);
      else if (!data.discussion) rv.recheck();
      return data;
    },
  };
  return rv;
}

/** Closes the Review or Approve box, shows `message` in the toolbar and reads the discussion again. */
function unknown(rv, message) {
  const anchor = pop.anchor;
  closeReviewBox();
  rv.ctx.flash(message);
  rv.recheck(anchor);
}

/** True if the box is open for a control of the panel. The bulk bar opens boxes too. */
const panelBox = () => pop.matches(':popover-open') && !!pop.anchor?.closest('#panel');

/** Closes the box if a control of the panel opened it. */
export function closePanelBox() {
  if (panelBox()) pop.hidePopover();
}

/** Closes an open Review or Approve box for a new discussion, and says so in the toolbar with the error that the box showed. */
function closeForNewState(ctx) {
  if (!panelBox()) return;
  const error = pop.querySelector('.editor-error')?.textContent;
  closeWith(pop.firstChild, pop.anchor);
  ctx.flash(`${error ? `${error} ` : ''}Discussion updated. Reopen the dialog to continue.`);
}

/** The pending review of the user if it is of an older commit than the head of the row, else null. */
function stalePending(rv) {
  const p = rv.data?.pending;
  return p?.commit && p.commit !== rv.row.head_sha ? p : null;
}

const staleText = (p) => `Your pending review (${plural(p.comments, 'comment')}) is of an older commit, ${p.commit.slice(0, 7)}. To approve, first submit it as a comment or discard it.`;

/** The line about the pending comments that the review publishes. */
const pendingLine = (ref) => h('p', { class: 'muted' }, ref?.comments ? `The review publishes your ${plural(ref.comments, 'pending comment')}.` : 'You have no pending comments.');

/** The line about the drafts of the PR that are not sent, or null. */
function draftsLine(rv) {
  const n = rv.drafts('').filter(([k, d]) => !['review', 'approve', 'close'].includes(k) && !k.startsWith('agent:') && !d.disposition && d.text).length;
  return n > 0 && h('p', { class: 'muted' }, n === 1 ? '1 draft is not sent and is not part of this review.' : `${n} drafts are not sent and are not part of this review.`);
}

/**
 * The notice about a pending review of an older commit, with `Submit as comment` and `Discard`.
 * The writes run in the editor `ed` and send `ref` and `head`, the pending review and the commit
 * that the box shows. After a write, `reopen` shows the box with the new state.
 */
function staleNotice(rv, stale, ref, head, ed, reopen) {
  const act = (text, fn, cls) => h('button', { class: cls, onclick: fn }, text);
  return h('div', { class: 'notice' }, h('p', null, staleText(stale)),
    act('Submit as comment', () => ed.run(() => rv.post('submit', { event: 'COMMENT', body: '', head, pending: ref }), true, reopen)),
    ' ', act('Discard', () => discard(ref) && ed.run(() => rv.post('discard', { pending: ref }), true, reopen), 'danger'));
}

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
 * buttons are disabled. With `line`, Enter sends too. `el.box` can name a fieldset that holds the editor.
 */
export function editor(rv, key, opts) {
  const { label, send, close, back, initial = '', placeholder = '', rows = 4, extra = [], empty = false, blocked = false, line = false, info = () => ({}) } = opts;
  const area = h('textarea', { rows, placeholder, value: rv.draft(key)?.text ?? initial, 'aria-label': placeholder || label });
  const error = h('div', { class: 'bad editor-error', role: 'alert' });
  const finish = () => {
    // The focus goes back only from the editor: a write ends after the user can move on.
    const had = el.contains(document.activeElement) || document.activeElement === document.body;
    close();
    if (had) back?.();
  };
  const el = h('fieldset', { class: 'editor', 'data-draft': key });
  const box = () => el.box ?? el;
  /**
   * Runs the write `fn(text)`: one at a time. With `keep`, the text is not the content of the write:
   * it is not needed and stays. `done` runs after a write that succeeds.
   */
  const run = async (fn, keep = false, done = finish) => {
    if (box().disabled) return;
    if (!keep && !(typeof empty === 'function' ? empty() : empty) && !area.value.trim()) return area.focus();
    error.textContent = '';
    const text = area.value;
    // The write shows the new discussion before it returns, and that must not open the draft again.
    if (!keep) rv.setDraft(key, '');
    try {
      await write(rv, box(), () => fn(text));
    } catch (e) {
      if (!keep && (text !== initial || info().event)) rv.setDraft(key, text, info());
      report(rv, el, error, e.message);
      area.focus();
      return;
    }
    if (!keep) area.value = '';
    done();
  };
  const submit = (keyboard) => {
    if (!blocked && !opts.preview?.(keyboard)) run(send);
  };
  const button = (text, fn, cls) => h('button', { class: cls, disabled: blocked, onclick: () => run(fn) }, text);
  area.addEventListener('input', () => rv.setDraft(key, area.value !== initial ? area.value : '', info()));
  area.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && (e.metaKey || e.ctrlKey || line)) {
      e.preventDefault();
      submit(true);
    }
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
      h('button', { class: 'primary', disabled: blocked, onclick: () => submit(false) }, label)));
  el.area = area;
  el.error = error;
  el.run = run;
  return el;
}

/** Add text to the local review summary. */
export function appendReview(rv, body) {
  const draft = rv.draft('review');
  rv.setDraft('review', [draft?.text, body].filter(Boolean).join('\n\n'), { event: draft?.event ?? 'COMMENT' });
  rv.refresh?.();
}

// The same draft can open in Discussion and the diff while a write is in progress.
const posting = new Set();

/**
 * Route a draft to the AI queue, the review, or an explicit standalone post. The review is the
 * default when `send` is given, unless `ai` is true or the source is in the AI queue. `label` names
 * the review route.
 */
export function replyEditor(rv, key, source, opts) {
  const id = source.id ?? source.label;
  const queued = () => rv.agent?.queued(id);
  const post = opts.post ?? (opts.send && (source.thread
    ? (body) => rv.post('inline', { thread: source.thread, body })
    : source.target && ((body) => {
      const { head, merge_base } = opts.info?.() ?? {};
      return rv.post('inline', { head, merge_base, ...source.target, body });
    })));
  const to = h('select', { class: 'reply-route', 'aria-label': 'Destination' },
    opts.ai !== false && h('option', { value: 'batch' }, 'Queue for AI'),
    opts.send && h('option', { value: 'github' }, opts.label ?? 'Add to review'),
    post && h('option', { value: 'post' }, 'Post comment'));
  const draft = rv.draft(key);
  to.value = draft?.route === 'codex' ? 'batch' : draft?.route ?? (opts.ai !== true && opts.send && !queued() ? 'github' : 'batch');
  if (!to.value) to.selectedIndex = 0;
  const send = async (body) => {
    if (!to.value) throw new Error('This thread has no GitHub destination.');
    const write = `${rv.row.repo}#${rv.row.number}:${key}`;
    if (posting.has(write)) throw new Error('This comment is already being sent.');
    posting.add(write);
    try {
      return await dispatch(body);
    } finally {
      posting.delete(write);
    }
  };
  const dispatch = async (body) => {
    let result;
    if (to.value === 'post') result = await post(body);
    else if (to.value === 'github') result = await opts.send(body);
    else {
      if (!rv.agent) throw new Error('The AI is not ready. Try again in a moment.');
      result = await rv.agent.ask(source, body, 'batch');
    }
    await opts.onSuccess?.(to.value === 'post' ? 'posted' : to.value === 'github' ? 'review' : 'queued', body, result);
    return result;
  };
  const ed = editor(rv, key, {
    preview: keyboard => {
      if (to.value !== 'post' || (!keyboard && previewText === ed.area.value)) return false;
      showPreview();
      return true;
    },
    ...opts, send, blocked: opts.blocked || !to.value, empty: () => to.value === 'batch', placeholder: 'Write a reply…', rows: 3,
    info: () => ({ ...opts.info?.(), route: to.value }),
  });
  let initial = opts.initial ?? '';
  let previewText = null;
  const preview = h('div', { class: 'comment-preview', hidden: true });
  const remove = h('button', { onclick: () => rv.agent.keepQueued(id) || ed.run(() => rv.agent.ask(source, '', 'remove'), true) }, 'Remove from queue');
  const submit = ed.querySelector('.primary');
  const quote = opts.quote && h('details', null, h('summary', null, 'Includes the quoted comment'), h('pre', null, opts.quote));
  const showPreview = () => {
    if (!ed.area.value.trim()) return ed.area.focus();
    previewText = ed.area.value;
    preview.replaceChildren(h('p', { class: 'muted' }, 'This comment will be published on GitHub.'),
      markdown([opts.quote, previewText].filter(Boolean).join('\n\n')));
    preview.hidden = false;
    submit.textContent = 'Post comment';
  };
  const clearPreview = () => {
    previewText = null;
    preview.hidden = true;
    to.refresh();
  };
  ed.previewPost = () => {
    if (!post) return;
    to.value = 'post';
    to.refresh();
    showPreview();
  };
  ed.addToReview = () => {
    if (!opts.send) return;
    to.value = 'github';
    to.refresh();
    ed.run(send);
  };
  ed.area.addEventListener('input', clearPreview);
  to.refresh = () => {
    if (!draft && opts.initial === undefined && ed.area.value === initial) {
      initial = rv.agent?.question(id) ?? '';
      ed.area.value = initial;
    }
    remove.hidden = opts.ai === false || !queued();
    const name = rv.agent?.destination() ?? 'Astra';
    const aiOption = to.querySelector('option[value="batch"]');
    if (aiOption) aiOption.textContent = `Queue for AI · ${name}`;
    ed.area.placeholder = to.value === 'batch' ? 'Optional note…' : 'Write a reply…';
    if (quote) quote.hidden = to.value === 'batch';
    submit.textContent = to.value === 'post' ? (previewText === ed.area.value ? 'Post comment' : 'Preview comment…') : to.value === 'github'
      ? opts.label ?? 'Add to review' : queued() ? 'Update AI queue' : 'Queue for AI';
  };
  to.onchange = () => {
    ed.error.textContent = '';
    clearPreview();
    ed.area.dispatchEvent(new Event('input'));
    ed.area.focus();
  };
  to.refresh();
  const header = h('div', { class: 'editor-route', hidden: !to.value }, h('label', null, 'To ', to), remove);
  if (quote) ed.prepend(quote);
  ed.prepend(header);
  submit.hidden = !to.value;
  ed.querySelector('.editor-bar').before(preview);
  return ed;
}

const pop = h('div', { class: 'apop rpop', popover: 'auto' });
pop.addEventListener('toggle', (e) => {
  if (e.newState !== 'closed' || !pop.anchor) return;
  pop.anchor.setAttribute('aria-expanded', 'false');
  pop.anchor = null;
});

/**
 * Shows the nodes in a box below the anchor or above it, inside the panel or the table that holds
 * the anchor, and focuses the first field.
 */
export function openBox(anchor, ...nodes) {
  const box = h('fieldset', { class: 'box' }, ...nodes);
  const host = anchor.closest('dialog') ?? document.body;
  if (pop.parentNode !== host) host.append(pop);
  pop.replaceChildren(box);
  if (!pop.matches(':popover-open')) pop.showPopover();
  pop.anchor?.setAttribute('aria-expanded', 'false');
  pop.anchor = anchor;
  anchor.setAttribute('aria-expanded', 'true');
  const within = (anchor.closest('#panel') ?? document.getElementById('scroll')).getBoundingClientRect();
  placeBox(pop, anchor, { width: 420, align: 'right', need: 300, within });
  (pop.querySelector('textarea:not(:disabled)') ?? pop.querySelector('button:not(:disabled)'))?.focus();
  return box;
}

/** Closes the Review or Approve box. */
export function closeReviewBox() {
  if (pop.matches(':popover-open')) pop.hidePopover();
}

/** True if the box is open and shows `el`. */
const isOpen = (el) => pop.matches(':popover-open') && pop.contains(el);

/** Closes the box if it still shows `el`, and focuses the anchor. */
function closeWith(el, anchor) {
  if (!isOpen(el)) return;
  closeReviewBox();
  anchor.focus();
}

/**
 * The box to submit the pending review, or to make a review, with a body and a verdict. It sends
 * the pending review and the head that it shows.
 */
function reviewBox(anchor, rv) {
  const ref = rv.pendingRef();
  const head = rv.headSha();
  const stale = stalePending(rv);
  const own = rv.row.author === rv.ctx.me;
  // GitHub has an approval of this commit by the user already: the server refuses a second one.
  const done = myApproval(rv.row, rv.ctx.me) === 'head';
  const noApprove = stale ? staleText(stale) : done && 'You approved this commit already.';
  const kept = rv.draft('review')?.event ?? 'COMMENT';
  // A kept approval that the box cannot send becomes a comment.
  const verdict = kept === 'APPROVE' && noApprove ? 'COMMENT' : kept;
  const events = [['COMMENT', 'Comment'], ['APPROVE', 'Approve'], ['REQUEST_CHANGES', 'Request changes']];
  // GitHub refuses an approval or a change request on a PR of its author.
  const choice = own ? h('p', { class: 'muted' }, 'This is your PR: the review is a comment.')
    : h('fieldset', { class: 'rchoice' }, h('legend', null, 'Verdict'),
      events.map(([value, text]) => h('label', { title: value === 'APPROVE' && noApprove ? noApprove : null },
        h('input', {
          type: 'radio', name: `event-${rv.row.number}`, value, checked: value === verdict,
          disabled: value === 'APPROVE' && !!noApprove, onchange: () => rv.setDraft('review', ed.area.value, { event: value }),
        }), ` ${text}`)));
  const event = () => choice.querySelector('input:checked')?.value ?? 'COMMENT';
  const ed = editor(rv, 'review', {
    label: 'Submit review', placeholder: 'Review summary', rows: 5, empty: true,
    close: () => closeWith(ed, anchor), info: () => ({ event: event() }),
    send: (body) => {
      // GitHub needs a body for a comment or a change request that has no inline comment.
      if (!body.trim() && event() !== 'APPROVE' && !ref?.comments) throw new Error('Write a summary, or add inline comments first.');
      return rv.post('submit', { event: event(), body, head, pending: ref });
    },
    extra: [ref && !stale && h('button', { class: 'danger', onclick: () => discard(ref) && ed.run(() => rv.post('discard', { pending: ref }), true) }, 'Discard pending comments')],
  });
  ed.box = openBox(anchor,
    h('div', { class: 'apop-title' }, `Review of #${rv.row.number}`),
    stale && staleNotice(rv, stale, ref, head, ed, () => isOpen(ed) && reviewBox(anchor, rv)),
    pendingLine(ref), draftsLine(rv), choice, ed);
}

/**
 * The box that closes PRs, with an optional message. `send(body)` makes the writes. `rv` keeps the
 * message as a draft; `lines` show above it.
 */
export function closeBox(anchor, rv, { title, label, lines = [], send }) {
  const ed = editor(rv, 'close', {
    label, placeholder: 'Message (optional)', rows: 3, empty: true, close: () => closeWith(ed, anchor), send,
  });
  ed.querySelector('button.primary').classList.add('danger');
  ed.box = openBox(anchor, h('div', { class: 'apop-title' }, title), ...lines, ed);
}

/** Asks the user to confirm the discard of the pending review `ref`. */
const discard = (ref) => confirm(`Delete your pending review with ${plural(ref.comments, 'comment')}? This cannot be undone.`);

/**
 * The box to approve the head at once, with an optional message, and to queue the PR for merge.
 * After an approval of the head by the user, the box only queues the PR. It sends the pending review
 * and the head that it shows.
 */
function approveBox(anchor, rv) {
  const ref = rv.pendingRef();
  const stale = stalePending(rv);
  const command = rv.ctx.queueCommand(rv.row.repo);
  const mine = myApproval(rv.row, rv.ctx.me);
  const head = rv.headSha();
  const commit = head.slice(0, 7);
  const close = () => closeWith(ed ?? box, anchor);
  let ed = null;
  let box = null;
  if (mine === 'head') {
    const error = h('div', { class: 'bad editor-error', role: 'alert' });
    const queue = async () => {
      if (box.disabled) return;
      error.textContent = '';
      try {
        await write(rv, box, () => rv.post('queue', { head }));
      } catch (e) {
        return report(rv, box, error, e.message);
      }
      close();
    };
    const go = h('button', { class: 'primary', onclick: queue }, 'Queue for merge');
    box = openBox(anchor,
      h('div', { class: 'apop-title' }, `#${rv.row.number} is approved`),
      h('p', { class: 'muted' }, `You approved this commit, ${commit}. Queue for merge adds the comment “${command}”.`), error,
      h('div', { class: 'editor-bar' }, h('span', { class: 'spacer' }), h('button', { onclick: close }, 'Cancel'), go));
    go.focus();
    return;
  }
  // The approval needs the head of the diff, so that the server can check it.
  const approve = (queue) => (body) => rv.post('submit', { event: 'APPROVE', body, head, pending: ref, ...(queue && { queue }) });
  ed = editor(rv, 'approve', {
    label: 'Approve', placeholder: 'Message (optional)', rows: 3, empty: true, close, blocked: !!stale,
    send: approve(false),
    extra: command ? [['Approve and queue for merge', approve(true)]] : [],
  });
  ed.box = openBox(anchor,
    h('div', { class: 'apop-title' }, `Approve commit ${commit} of #${rv.row.number}`),
    stale && staleNotice(rv, stale, ref, head, ed, () => isOpen(ed) && approveBox(anchor, rv)),
    mine === 'old' && h('p', { class: 'muted' }, 'You approved an older commit.'),
    pendingLine(ref), draftsLine(rv),
    command && h('p', { class: 'muted' }, `Queue for merge adds the comment “${command}”.`),
    ed);
}

/**
 * The Close, Review and Approve buttons of the panel header. `rv.refresh()` shows a new state of
 * the row and of the discussion on them. A closed PR has none, a PR of the user has no Approve,
 * and Close needs the permission to close.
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
  const close = opener((b) => closeBox(b, rv, {
    title: `Close #${rv.row.number}`, label: 'Close PR', send: (body) => rv.post('close', { body }),
    lines: [h('p', { class: 'muted' }, 'The message goes to the PR as a comment before the close.')],
  }), { class: 'quiet', title: 'Close this PR' }, 'Close PR');
  const review = opener(reviewBox, null, 'Review', count);
  rv.openReview = () => review.click();
  const approve = opener(approveBox);
  rv.refresh = () => {
    const { row, ctx } = rv;
    const n = rv.data?.pending?.comments ?? 0;
    const stale = stalePending(rv);
    const mine = myApproval(row, ctx.me);
    const yes = mine === 'head';
    const command = ctx.queueCommand(row.repo);
    // The boxes need the pending review from a discussion read.
    const wait = rv.busy || !rv.data;
    close.hidden = !!skipReason(row, 'close', ctx);
    close.disabled = rv.busy;
    review.hidden = row.state !== 'open';
    review.disabled = wait;
    review.title = wait ? 'Reading the discussion.' : stale ? staleText(stale) : 'Submit your review';
    count.hidden = n === 0;
    count.textContent = String(n);
    count.classList.toggle('stale', !!stale);
    count.title = plural(n, 'pending comment');
    approve.hidden = row.state !== 'open' || row.author === ctx.me;
    approve.textContent = yes ? 'Approved ✓' : 'Approve';
    approve.classList.toggle('approved', yes);
    approve.disabled = wait || (yes && !command);
    approve.title = wait ? 'Reading the discussion.' : mine === 'old' ? 'You approved an older commit. Approve this commit.'
      : !yes ? 'Approve this PR' : command ? 'You approved this commit. Queue it for merge.' : 'You approved this commit.';
  };
  rv.refresh();
  return h('span', { class: 'panel-review' }, close, review, approve);
}
