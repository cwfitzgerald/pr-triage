// The discussion tab: the description, comments, reviews and inline threads of a PR, oldest first.

import { h, extLink, githubHtml, avatar, age, stamp } from './dom.js';
import { editor } from './review.js';

const REVIEW = { approved: 'approved', changes_requested: 'requested changes', commented: 'reviewed', dismissed: 'review dismissed', pending: 'started a review' };
/** Storage key of the option that shows the inline threads. */
const THREADS_KEY = 'pr-triage.disc-threads';
const OLDER = { comments: 'comments', reviews: 'reviews', reviewThreads: 'code threads', timelineItems: 'timeline events' };

/** The line of an item: who, what and when. */
function head(item, now, what, tag = 'div') {
  return h(tag, { class: 'dc-head' }, avatar(item.author, item.avatar), h('b', null, item.author),
    item.role !== 'other' && h('span', { class: 'chip' }, item.role), what,
    h('span', { class: 'spacer' }),
    h('span', { class: 'muted', title: stamp(item.at) }, age(item.at, now)),
    item.url && extLink(item.url, '↗'));
}

/** The last lines of a diff hunk, with the added and removed lines colored. */
function hunk(text) {
  return h('pre', { class: 'dc-hunk' }, text.split('\n').map((l) => h('span', { class: l[0] === '+' ? 'add' : l[0] === '-' ? 'del' : null }, `${l}\n`)));
}

const pendingChip = () => h('span', { class: 'chip pending', title: 'Only you see it until you submit your review' }, 'pending');

/** One comment of a thread. A pending comment of the user can change or go. */
function threadComment(c, now, rv) {
  const own = rv && c.pending && c.mine;
  const error = h('span', { class: 'bad' });
  const text = githubHtml(c.html);
  const edit = () => {
    const ed = editor(rv, `edit:${c.id}`, {
      label: 'Save', initial: c.body, send: (body) => rv.post('edit', { comment: c.id, body }),
      cancel: () => ed.replaceWith(text),
    });
    text.replaceWith(ed);
    ed.area.focus();
  };
  const remove = async () => {
    if (!confirm('Delete this pending comment?')) return;
    try {
      error.textContent = (await rv.post('delete', { comment: c.id })).error ?? '';
    } catch (e) {
      error.textContent = e.message;
    }
  };
  const what = [c.pending && pendingChip(), own && [h('button', { class: 'link', onclick: edit }, 'Edit'), h('button', { class: 'link', onclick: remove }, 'Delete'), error]];
  return h('div', { class: 'dc-reply' }, head(c, now, what), text);
}

/** The reply field of a thread: a button that opens an editor. A reply goes into the pending review. */
function replyField(t, rv) {
  const key = `reply:${t.id}`;
  const slot = h('div', { class: 'dc-reply dc-answer' });
  const button = h('button', { class: 'reply-btn', onclick: () => open(true) }, 'Reply…');
  const open = (focus) => {
    const ed = editor(rv, key, {
      label: 'Add reply', placeholder: 'Reply', rows: 3,
      send: (body) => rv.post('reply', { thread: t.id, body }), cancel: () => slot.replaceChildren(button),
    });
    slot.replaceChildren(ed);
    if (focus) ed.area.focus();
  };
  // A reply that did not send opens again with its text.
  if (rv.hasDraft(key)) open(false);
  else slot.append(button);
  return slot;
}

/**
 * An inline thread: the place in the code, the hunk and the comments. `open` shows the comments.
 * With the review state `rv`, the thread has a reply field.
 */
export function threadCard(t, now, open = true, rv = null) {
  const n = t.comments.length + t.more_comments;
  const lines = t.start_line ? `${t.start_line}–${t.line}` : t.line;
  return h('details', { class: `dc thread${t.pending ? ' pending' : ''}`, open },
    h('summary', { class: 'dc-head' }, h('code', null, `${t.path}${t.line ? `:${lines}` : ''}`),
      t.pending && pendingChip(), t.resolved && h('span', { class: 'chip' }, 'resolved'), t.outdated && h('span', { class: 'chip' }, 'outdated'),
      h('span', { class: 'spacer' }), h('span', { class: 'muted' }, `${t.comments[0].author}, ${n} comment${n === 1 ? '' : 's'}`)),
    hunk(t.hunk),
    t.comments.map((c) => threadComment(c, now, rv)),
    t.more_comments > 0 && h('p', { class: 'dc-reply muted' }, `${t.more_comments} more comments on GitHub.`),
    rv && t.can_reply && replyField(t, rv));
}

function entry(item, now, rv) {
  if (item.kind === 'thread') return threadCard(item, now, !(item.resolved || item.outdated), rv);
  if (item.kind === 'event') {
    return h('div', { class: 'dc-event' }, h('b', null, item.author), ' ', item.url ? extLink(item.url, item.text) : item.text,
      ' ', h('span', { title: stamp(item.at) }, age(item.at, now)));
  }
  const what = item.kind === 'review' ? [h('span', { class: `rv rv-${item.state}` }, REVIEW[item.state] ?? item.state),
    item.state === 'pending' && pendingChip(),
    item.comments > 0 && h('span', { class: 'muted' }, `${item.comments} inline comment${item.comments === 1 ? '' : 's'}`)]
    : item.kind === 'description' && h('span', { class: 'muted' }, 'opened the PR');
  const body = item.html?.trim() && githubHtml(item.html);
  const cls = `dc ${item.kind}${item.kind === 'review' ? ` rv-${item.state}` : ''}`;
  // A bot comment starts closed.
  if (item.role === 'bot' && body) return h('details', { class: cls }, head(item, now, what, 'summary'), body);
  return h('article', { class: cls }, head(item, now, what), body);
}

/** The nodes of the discussion tab for the response of `/api/discussion`, with the review state `rv`. */
export function renderDiscussion(data, rv) {
  const now = Date.now();
  const older = Object.entries(data.older).map(([k, n]) => `${n} ${OLDER[k]}`).join(', ');
  const list = h('div', { class: 'disc' },
    entry({ ...data, kind: 'description', at: data.created_at }, now),
    older && h('p', { class: 'muted' }, `GitHub has more, older items: ${older}.`),
    data.items.map((i) => entry(i, now, rv)));
  const events = h('input', { type: 'checkbox', onchange: () => list.classList.toggle('with-events', events.checked) });
  const threads = h('input', { type: 'checkbox', checked: localStorage.getItem(THREADS_KEY) !== '0', onchange: () => {
    localStorage.setItem(THREADS_KEY, threads.checked ? '1' : '0');
    list.classList.toggle('no-threads', !threads.checked);
  } });
  list.classList.toggle('no-threads', !threads.checked);
  const count = (kind) => data.items.filter((i) => i.kind === kind).length;
  return [h('div', { class: 'dbar' }, h('label', null, threads, ` Inline comments (${count('thread')})`),
    h('label', null, events, ` Timeline events (${count('event')})`), h('span', { class: 'spacer' }),
    h('span', { class: 'muted', title: stamp(data.read_at) }, `Read from GitHub ${age(data.read_at, now)} ago`)), list];
}
