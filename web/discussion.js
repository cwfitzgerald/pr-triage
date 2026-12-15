// The discussion tab: the description, comments, reviews and inline threads of a PR, oldest first,
// and the drafts of new threads of the user.

import { h, extLink, githubHtml, avatar, age, stamp, placeBox } from './dom.js';
import { plural, nestThreads, draftMatches, latest } from './model.js';
import { appendReview, editor, replyEditor } from './review.js';

const REVIEW = { approved: 'approved', changes_requested: 'requested changes', commented: 'reviewed', dismissed: 'review dismissed', pending: 'started a review' };
/** Storage keys of the options that show the inline threads and the timeline events. */
const THREADS_KEY = 'pr-triage.disc-threads';
const EVENTS_KEY = 'pr-triage.disc-events';
const OLDER = { comments: 'comments', reviews: 'reviews', reviewThreads: 'code threads', timelineItems: 'timeline events' };

const REACTIONS = { thumbs_up: '👍', thumbs_down: '👎', laugh: '😄', hooray: '🎉', confused: '😕', heart: '❤️', rocket: '🚀', eyes: '👀' };
const reactionName = (content) => content.replace('_', ' ');

/** The box with the reactions that the user can add. */
const picker = h('div', { class: 'apop react-pop', popover: 'auto' });

/**
 * The reactions of an item as buttons, and a button that opens the picker. A click on a reaction
 * adds that of the user or removes it. A pending comment takes no reaction.
 */
function reactions(item, rv) {
  if (!rv || !item.id || item.pending) return null;
  const el = h('span', { class: 'reacts' });
  const send = async (content, on) => {
    picker.hidePopover();
    for (const b of el.children) b.disabled = true;
    try {
      const out = await rv.post('react', { subject: item.id, content: content.toUpperCase(), on });
      if (out.error) rv.ctx.flash(out.error);
    } catch (e) {
      rv.ctx.flash(e.message);
      for (const b of el.children) b.disabled = false;
    }
  };
  // A click in the summary of a card must not open or close the card.
  const button = (attrs, fn, ...kids) => h('button', { ...attrs, onclick: (e) => {
    e.preventDefault();
    fn();
  } }, kids);
  const mine = new Set();
  for (const r of item.reactions ?? []) {
    if (r.mine) mine.add(r.content);
    const more = r.count - r.who.length;
    const who = r.who.length ? `: ${r.who.join(', ')}${more > 0 ? ` and ${more} more` : ''}` : '';
    el.append(button({ class: `react${r.mine ? ' mine' : ''}`, 'aria-pressed': String(r.mine), title: `${reactionName(r.content)}${who}` },
      () => send(r.content, !r.mine), `${REACTIONS[r.content] ?? r.content} ${r.count}`));
  }
  const add = button({ class: 'react react-add', title: 'Add a reaction', 'aria-label': 'Add a reaction', 'aria-haspopup': 'true' }, () => {
    (add.closest('dialog') ?? document.body).append(picker);
    picker.replaceChildren(...Object.entries(REACTIONS).map(([content, emoji]) => h('button', {
      class: `react${mine.has(content) ? ' mine' : ''}`, title: reactionName(content), 'aria-pressed': String(mine.has(content)),
      onclick: () => send(content, !mine.has(content)),
    }, emoji)));
    placeBox(picker, add, { width: 252, align: 'right', need: 48 });
    picker.showPopover();
    picker.firstChild.focus();
  }, '☺');
  el.append(add);
  return el;
}

/** Focuses the first element for the selector that shows. */
const focusShown = (selector) => [...document.querySelectorAll(selector)].find((el) => el.checkVisibility())?.focus();

/** The line of an item: who, what and when. `tools` are controls before the reactions. */
function head(item, now, what, tag = 'div', rv = null, tools = null) {
  return h(tag, { class: 'dc-head' }, avatar(item.author, item.avatar), h('b', null, item.author),
    item.role !== 'other' && h('span', { class: 'chip' }, item.role), what,
    h('span', { class: 'spacer' }), tools, reactions(item, rv),
    h('span', { class: 'muted', title: stamp(item.at) }, age(item.at, now)),
    item.url && extLink(item.url, '↗'));
}

/** The last lines of a diff hunk, with the added and removed lines colored. */
function hunk(text) {
  return h('pre', { class: 'dc-hunk' }, text.split('\n').map((l) => h('span', { class: l[0] === '+' ? 'add' : l[0] === '-' ? 'del' : null }, `${l}\n`)));
}

const pendingChip = () => h('span', { class: 'chip pending', title: 'Only you see it until you submit your review' }, 'pending');
const confirmDelete = () => confirm('Delete this draft? This cannot be undone.');
const draftChip = () => h('span', { class: 'chip draft', title: 'Not sent to GitHub. Only this browser has it.' }, 'draft');
/** The editors that were open before the render that runs, by key (from `readerState`), or null. They open again with no draft note. */
let kept = null;

/**
 * A button with the name `name` that edits a text of the PR in place of the node `text`. `body()` is the markdown on
 * GitHub, and `send(text, base)` makes the write with `base`, the markdown that the edit started
 * from. `opts` go to the editor. An edit that did not send is a draft: `restore()` opens it again.
 */
export function editButton(rv, key, name, body, text, send, opts = {}) {
  const lf = (s) => s.replaceAll('\r\n', '\n');
  let slot = null;
  const button = h('button', { class: 'edit-btn', title: name, 'aria-label': name, 'data-edit': key, onclick: (e) => {
    e.preventDefault();
    open(true);
  } }, '✎');
  const open = (focus) => {
    if (slot?.parentNode) return slot.querySelector('textarea').focus();
    const card = text.parentElement?.closest('details');
    if (card) card.open = true;
    const base = rv.draft(key)?.base ?? body();
    const close = () => slot.replaceWith(text);
    // The editor has a row for each line of the text, from 4 to 20, unless `opts` gives the rows.
    const rows = Math.min(20, Math.max(4, lf(body()).split('\n').length + 1));
    const ed = editor(rv, key, {
      rows, ...opts, label: 'Save', initial: lf(body()), info: () => ({ base }), send: (t) => send(t, base),
      close, back: () => focusShown(`[data-edit="${key}"]`),
    });
    // An edit that did not send is a draft: it can go.
    const note = !focus && !kept?.has(key) && h('div', { class: 'draft-note' }, draftChip(),
      lf(base) === lf(body()) ? ' Not sent. ' : ' The text on GitHub changed after this edit started. ',
      h('button', { class: 'link', onclick: () => {
        if (!confirmDelete()) return;
        rv.setDraft(key, '');
        close();
        button.focus();
      } }, 'Delete draft'));
    slot = h('div', { class: 'dc-edit' }, note, ed);
    text.replaceWith(slot);
    if (focus) ed.area.focus();
  };
  button.restore = () => (kept?.has(key) || rv.draft(key)) && open(false);
  return button;
}

/** The Edit button of an item if the user can edit its text, else null. The editor shows in place of `text`. */
function itemEdit(item, text, rv) {
  if (!rv || item.body == null) return null;
  // A comment of a thread has no kind.
  const what = item.kind === 'description' ? 'the description' : `the ${item.kind ?? 'inline comment'} of ${item.author}`;
  const button = editButton(rv, `edit:${item.id}`, `Edit ${what}`, () => item.body, text, (body, base) => rv.post('edit', { id: item.id, base, body }));
  button.classList.add('react');
  return button;
}

/** One comment of a thread. A pending comment of the user can go. */
function threadComment(c, t, now, rv) {
  const error = h('div', { class: 'bad dc-error', role: 'alert' });
  const text = githubHtml(c.html);
  const edit = itemEdit(c, text, rv);
  const remove = rv && c.pending && c.mine && h('button', { class: 'link', onclick: async () => {
    if (!confirm('Delete this pending comment?')) return;
    error.textContent = '';
    remove.disabled = true;
    try {
      const out = await rv.post('delete', { comment: c.id });
      if (out.error) rv.ctx.flash(out.error);
      focusShown(`[data-key="${t.id}"] > summary`);
    } catch (e) {
      error.textContent = e.message;
    }
    remove.disabled = false;
  } }, 'Delete');
  const el = h('div', { class: 'dc-reply', 'data-comment': c.id }, head(c, now, [c.pending && pendingChip(), remove], 'div', rv, edit), text,
    replyField(c, rv, t), error);
  edit?.restore();
  return el;
}

/** Each reply stays with its source comment. */
function replyField(item, rv, thread = null) {
  if (!rv || item.pending) return null;
  const legacy = thread && item === thread.comments[0] && rv.draft(`reply:${thread.id}`);
  const key = `reply:${legacy ? thread.id : item.id ?? item.url}`;
  const slot = h('div', { class: 'dc-answer' });
  const button = h('button', { class: 'reply-btn', onclick: () => open(true) }, 'Reply…');
  const open = (focus) => {
    const label = `${item.author}${thread ? ` · ${where(thread)}` : ' · PR comment'}`;
    const body = commentText(item);
    const text = thread
      ? `Comment by ${item.author}:\n${body}\n\nThread at ${where(thread)}:\n${thread.hunk}\n\n${thread.comments.map((c) => `${c.author}:\n${commentText(c)}`).join('\n\n')}${thread.more_comments ? `\n\n${thread.more_comments} more comments are on GitHub.` : ''}`
      : `${item.author}:\n${body}`;
    const quote = !thread && `@${item.author}\n\n${body.split('\n').map((line) => `> ${line}`).join('\n')}`;
    const target = thread?.line && !thread.outdated
      ? { path: thread.path, side: thread.side, line: thread.line } : null;
    const ed = replyEditor(rv, key, { id: item.id ?? item.url, label, text, target, thread: thread?.id }, {
      quote, recipient: thread ? 'GitHub review' : `GitHub · @${item.author}`, label: thread ? undefined : 'Add to review summary',
      send: thread ? thread.can_reply && ((body) => rv.post('reply', { thread: thread.id, body }))
        : (reply) => appendReview(rv, `${quote}\n\n${reply}`),
      post: !thread ? (reply) => rv.post('comment', { body: `${quote}\n\n${reply}` }) : undefined,
      close: () => slot.replaceChildren(button), back: () => button.focus(),
    });
    // A reply that did not send is a draft: it can go.
    const note = !focus && !kept?.has(key) && h('div', { class: 'draft-note' }, draftChip(), ' Not sent. ',
      h('button', { class: 'link', onclick: () => {
        if (!confirmDelete()) return;
        rv.setDraft(key, '');
        slot.replaceChildren(button);
        button.focus();
      } }, 'Delete draft'));
    slot.replaceChildren(...[note, ed].filter(Boolean));
    if (focus) ed.area.focus();
  };
  if (kept?.has(key) || rv.draft(key)) open(false);
  else slot.append(button);
  const privateReplies = h('div', { 'data-ai-source': item.id ?? item.url });
  rv.agent?.attach(privateReplies);
  return h('div', null, slot, privateReplies);
}

/** The field for a comment on the PR: a button that opens an editor. GitHub publishes the comment at once. */
function commentField(rv) {
  const key = 'comment';
  const slot = h('div', { class: 'dc dc-comment' });
  const button = h('button', { class: 'reply-btn', onclick: () => open(true) }, 'Comment…');
  const open = (focus) => {
    const ed = editor(rv, key, {
      label: 'Comment', placeholder: 'Comment on the PR. GitHub publishes it at once.',
      send: (body) => rv.post('comment', { body }),
      close: () => slot.replaceChildren(button), back: () => focusShown('.dc-comment .reply-btn'),
    });
    slot.replaceChildren(ed);
    if (focus) ed.area.focus();
  };
  if (kept?.has(key) || rv.draft(key)) open(false);
  else slot.append(button);
  return slot;
}

/** The readable text of a comment, with line breaks between HTML blocks. */
function commentText(item) {
  if (item.body != null) return item.body;
  const text = githubHtml(item.html ?? '');
  for (const block of text.querySelectorAll('p, div, pre, li, blockquote, h1, h2, h3, h4, h5, h6, tr, br')) block.append('\n');
  return text.textContent.trim();
}

/** The place of a thread or of a draft in the code, as `path:line` or `path:start–end`. */
const where = (t) => `${t.path}${t.line ? `:${t.start_line ? `${t.start_line}–${t.line}` : t.line}` : ''}`;

/**
 * An inline thread: the place in the code, the hunk and the comments. `open` shows the comments.
 * With the review state `rv`, the thread has a reply field.
 */
export function threadCard(t, now, open = true, rv = null) {
  const n = t.comments.length + t.more_comments;
  return h('details', { class: `dc thread${t.pending ? ' pending' : ''}`, open, 'data-key': t.id },
    h('summary', { class: 'dc-head' }, h('code', { class: 'dc-where', title: where(t) }, where(t)),
      t.pending && pendingChip(), t.resolved && h('span', { class: 'chip' }, 'resolved'), t.outdated && h('span', { class: 'chip' }, 'outdated'),
      h('span', { class: 'spacer' }), h('span', { class: 'muted' }, `${t.comments[0].author}, ${plural(n, 'comment')}`)),
    hunk(t.hunk),
    t.comments.map((c) => threadComment(c, t, now, rv)),
    t.more_comments > 0 && h('p', { class: 'dc-reply muted' }, `${t.more_comments} more comments on GitHub.`));
}

/** A draft of a new thread: its place and text, a button that opens it in the diff, and a button that deletes it. */
function draftCard(key, d, rv) {
  const t = d.target;
  const current = draftMatches(d, rv.revision);
  return h('article', { class: 'dc thread draft', 'data-key': `draft:${key}` },
    h('div', { class: 'dc-head' }, h('code', { class: 'dc-where', title: where(t) }, where(t)), draftChip(),
      h('span', { class: 'spacer' }),
      current && h('button', { class: 'link', title: 'Open the draft in the diff', onclick: () => rv.openDraft(key, t) }, 'Continue'),
      h('button', { class: 'link', onclick: () => confirmDelete() && rv.setDraft(key, '') }, 'Delete draft')),
    !current && h('p', { class: 'draft-note' }, 'This draft is not attached to the current diff. Copy its text to a new comment, or delete it.'),
    h('div', { class: 'md draft-text' }, d.text));
}

function entry(item, now, rv) {
  if (item.kind === 'thread') return threadCard(item, now, !(item.resolved || item.outdated), rv);
  const key = item.url ?? `${item.kind}:${item.at}`;
  if (item.kind === 'event') {
    return h('div', { class: 'dc-event', 'data-key': `${key}:${item.text}` }, h('b', null, item.author), ' ', item.url ? extLink(item.url, item.text) : item.text,
      ' ', h('span', { title: stamp(item.at) }, age(item.at, now)));
  }
  const what = item.kind === 'review' ? [h('span', { class: `rv rv-${item.state}` }, REVIEW[item.state] ?? item.state),
    item.state === 'pending' && pendingChip(),
    item.comments > 0 && h('span', { class: 'muted' }, plural(item.comments, 'inline comment'))]
    : item.kind === 'description' && h('span', { class: 'muted' }, 'opened the PR');
  // An empty text that can change has a place for the editor.
  const body = item.html?.trim() ? githubHtml(item.html) : document.createComment('');
  const edit = itemEdit(item, body, rv);
  const cls = `dc ${item.kind}${item.kind === 'review' ? ` rv-${item.state}` : ''}`;
  // A bot comment starts closed.
  const el = item.role === 'bot' && item.html?.trim() ? h('details', { class: cls, 'data-key': key }, head(item, now, what, 'summary', rv, edit), body)
    : h('article', { class: cls, 'data-key': key }, head(item, now, what, 'div', rv, edit), body);
  if (item.kind === 'comment' || (item.kind === 'review' && item.html?.trim())) {
    const actions = replyField(item, rv);
    if (actions) el.append(actions);
  }
  edit?.restore();
  return el;
}

/**
 * The state of the reader in a discussion tab body: the open state of each card that can close, the
 * first card in view with its distance from the top of the list, and the open editors that no write
 * holds, by key, with the caret, the scroll and the focus.
 */
export function readerState(body) {
  const list = body.querySelector('.disc');
  if (!list || !list.checkVisibility()) return body.reader ?? null;
  const top = list.getBoundingClientRect().top;
  const first = [...list.children].find((c) => c.dataset.key && c.checkVisibility() && c.getBoundingClientRect().bottom > top);
  const editors = [...list.querySelectorAll('fieldset.editor[data-draft]')].filter((f) => !f.disabled).map((f) => {
    const { selectionStart: start, selectionEnd: end, scrollTop: scroll } = f.querySelector('textarea');
    return [f.dataset.draft, { start, end, scroll, focused: f.contains(document.activeElement) }];
  });
  return {
    open: new Map([...list.querySelectorAll('details[data-key]')].map((d) => [d.dataset.key, d.open])),
    key: first?.dataset.key, offset: first ? first.getBoundingClientRect().top - top : 0, scroll: list.scrollTop,
    editors: new Map(editors),
  };
}

/** Scrolls the list of a new body so that the first card of `state` is where it was, and gives the editors their caret and focus. */
export function restoreScroll(body, state) {
  const list = body.querySelector('.disc');
  if (!list || !state) return;
  const first = state.key && [...list.children].find((c) => c.dataset.key === state.key);
  list.scrollTop = first ? list.scrollTop + first.getBoundingClientRect().top - list.getBoundingClientRect().top - state.offset : state.scroll;
  for (const [key, e] of state.editors) {
    const area = list.querySelector(`[data-draft="${CSS.escape(key)}"] textarea`);
    if (!area) continue;
    area.scrollTop = e.scroll;
    if (!e.focused) continue;
    area.focus({ preventScroll: true });
    area.setSelectionRange(e.start, e.end);
  }
}

/**
 * The nodes of the discussion tab for the response of `/api/discussion`, with the review state `rv`.
 * `state` (from `readerState`) gives the open state of the cards.
 */
export function renderDiscussion(data, rv, state = null) {
  const now = Date.now();
  kept = state?.editors ?? null;
  const older = Object.entries(data.older).map(([k, n]) => `${n} ${OLDER[k]}`).join(', ');
  const drafts = rv.drafts('new:').filter(([, d]) => d.target);
  const draftCards = drafts.map(([key, d]) => draftCard(key, d, rv));
  // A review holds its threads below it, indented, and the pending review holds the drafts of new threads.
  const indent = (el) => {
    el.classList.add('nested');
    return el;
  };
  const pending = data.items.some((i) => i.kind === 'review' && i.state === 'pending');
  const comment = commentField(rv);
  const list = h('div', { class: 'disc' },
    entry({ ...data, kind: 'description', at: data.created_at }, now, rv),
    h('details', { class: 'dc ai-discussion', 'data-key': 'ai', hidden: true }),
    older && h('p', { class: 'muted' }, `GitHub has more, older items: ${older}.`),
    nestThreads(data.items).map(([i, threads]) => [entry(i, now, rv), threads.map((t) => indent(entry(t, now, rv))),
      i.kind === 'review' && i.state === 'pending' && draftCards.map(indent)]),
    !pending && draftCards,
    comment);
  kept = null;
  for (const d of list.querySelectorAll('details[data-key]')) if (state?.open.has(d.dataset.key)) d.open = state.open.get(d.dataset.key);
  /** A checkbox that the browser keeps. `apply(checked)` shows its effect on the list. */
  const option = (storage, def, apply) => {
    const box = h('input', { type: 'checkbox', checked: (localStorage.getItem(storage) ?? (def ? '1' : '0')) === '1', onchange: () => {
      localStorage.setItem(storage, box.checked ? '1' : '0');
      apply(box.checked);
    } });
    apply(box.checked);
    return box;
  };
  const count = (kind) => data.items.filter((i) => i.kind === kind).length;
  return [h('div', { class: 'dbar' }, h('label', null, option(THREADS_KEY, true, (on) => list.classList.toggle('no-threads', !on)), ` Inline comments (${count('thread') + drafts.length})`),
    h('label', null, option(EVENTS_KEY, false, (on) => list.classList.toggle('with-events', on)), ` Timeline events (${count('event')})`), h('span', { class: 'spacer' }),
    freshness(data, rv)), list];
}

/**
 * The age of the last change of the PR on GitHub, and of the newest check that it is current: the
 * read of the discussion, the last sync of the repository or a refresh of the PR.
 */
export function freshness(data, rv) {
  const now = Date.now();
  const checked = latest(data.read_at, rv.ctx.checkedAt(rv.row));
  return h('span', { class: 'muted disc-age', title: `Last change on GitHub: ${stamp(rv.row.updated_at)}\nChecked: ${stamp(checked)}\nDiscussion read: ${stamp(data.read_at)}` },
    `Last change ${age(rv.row.updated_at, now)} ago, as of ${age(checked, now)} ago`);
}
