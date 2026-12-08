// The discussion tab: the description, comments, reviews and inline threads of a PR, oldest first.

import { h, extLink, githubHtml, avatar, age, stamp } from './dom.js';

const REVIEW = { approved: 'approved', changes_requested: 'requested changes', commented: 'reviewed', dismissed: 'review dismissed' };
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

/** An inline thread: the place in the code, the hunk and the comments. `open` shows the comments. */
export function threadCard(t, now, open = true) {
  const n = t.comments.length + t.more_comments;
  return h('details', { class: 'dc thread', open },
    h('summary', { class: 'dc-head' }, h('code', null, `${t.path}${t.line ? `:${t.line}` : ''}`),
      t.resolved && h('span', { class: 'chip' }, 'resolved'), t.outdated && h('span', { class: 'chip' }, 'outdated'),
      h('span', { class: 'spacer' }), h('span', { class: 'muted' }, `${t.comments[0].author}, ${n} comment${n === 1 ? '' : 's'}`)),
    hunk(t.hunk),
    t.comments.map((c) => h('div', { class: 'dc-reply' }, head(c, now), githubHtml(c.html))),
    t.more_comments > 0 && h('p', { class: 'dc-reply muted' }, `${t.more_comments} more comments on GitHub.`));
}

function entry(item, now) {
  if (item.kind === 'thread') return threadCard(item, now, !(item.resolved || item.outdated));
  if (item.kind === 'event') {
    return h('div', { class: 'dc-event' }, h('b', null, item.author), ' ', item.url ? extLink(item.url, item.text) : item.text,
      ' ', h('span', { title: stamp(item.at) }, age(item.at, now)));
  }
  const what = item.kind === 'review' ? h('span', { class: `rv rv-${item.state}` }, REVIEW[item.state] ?? item.state)
    : item.kind === 'description' && h('span', { class: 'muted' }, 'opened the PR');
  const body = item.html?.trim() && githubHtml(item.html);
  const cls = `dc ${item.kind}${item.kind === 'review' ? ` rv-${item.state}` : ''}`;
  // A bot comment starts closed.
  if (item.role === 'bot' && body) return h('details', { class: cls }, head(item, now, what, 'summary'), body);
  return h('article', { class: cls }, head(item, now, what), body);
}

/** The nodes of the discussion tab for the response of `/api/discussion`. */
export function renderDiscussion(data) {
  const now = Date.now();
  const older = Object.entries(data.older).map(([k, n]) => `${n} ${OLDER[k]}`).join(', ');
  const list = h('div', { class: 'disc' },
    entry({ ...data, kind: 'description', at: data.created_at }, now),
    older && h('p', { class: 'muted' }, `GitHub has more, older items: ${older}.`),
    data.items.map((i) => entry(i, now)));
  const events = h('input', { type: 'checkbox', onchange: () => list.classList.toggle('with-events', events.checked) });
  const n = data.items.filter((i) => i.kind === 'event').length;
  return [h('div', { class: 'dbar' }, h('label', null, events, ` Timeline events (${n})`), h('span', { class: 'spacer' }),
    h('span', { class: 'muted', title: stamp(data.read_at) }, `Read from GitHub ${age(data.read_at, now)} ago`)), list];
}
