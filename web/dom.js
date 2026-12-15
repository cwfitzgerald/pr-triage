// DOM helpers: element creation that never parses strings as HTML, sanitized markdown, time formats,
// the place of a popover box, and JSON writes.

import { marked } from './vendor/marked.esm.js';
import DOMPurify from './vendor/purify.es.mjs';
import { localDate } from './model.js';

const PROPS = new Set(['value', 'checked', 'selected']);

/**
 * Creates an element. String children become text nodes; null, false and '' children are skipped.
 * Attributes named `on<event>` add listeners; `class`, `value`, `checked` and `selected` set
 * properties; null and false skip the attribute.
 */
export function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs ?? {})) {
    if (v == null || v === false) continue;
    if (k === 'class') el.className = v;
    else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (PROPS.has(k)) el[k] = v;
    else el.setAttribute(k, v === true ? '' : String(v));
  }
  for (const c of children.flat(Infinity)) if (c != null && c !== false && c !== '') el.append(c);
  return el;
}

/**
 * Places the fixed box `pop` below the anchor, or above it if the room below is under `need` pixels
 * and the room above is larger. `align` puts the left or the right edge of the box at that edge of
 * the anchor. The box stays inside `within` (a rect, by default the window) sideways.
 */
export function placeBox(pop, anchor, { width, align = 'left', need = 240, within = null }) {
  const a = anchor.getBoundingClientRect();
  const vw = document.documentElement.clientWidth;
  const { left: lo, right: hi } = within ?? { left: 0, right: vw };
  const w = Math.min(width, hi - lo - 16);
  const below = window.innerHeight - a.bottom;
  const up = below < need && a.top > below;
  Object.assign(pop.style, {
    width: `${w}px`,
    left: `${Math.max(lo + 8, Math.min(align === 'left' ? a.left : a.right - w, hi - 8 - w))}px`,
    top: up ? 'auto' : `${a.bottom + 2}px`,
    bottom: up ? `${window.innerHeight - a.top + 2}px` : 'auto',
    maxHeight: `${Math.max(120, (up ? a.top : below) - 12)}px`,
  });
}

/**
 * Sends `body` as JSON in a POST, or in another `method`, and returns the JSON response. A failure
 * throws an error with the text of the server and the HTTP `status`.
 */
export async function postJson(path, body, method = 'POST') {
  const res = await fetch(path, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const text = await res.text();
  let data = null;
  try {
    data = JSON.parse(text);
  } catch {
    // An error from outside the route is plain text.
  }
  if (!res.ok || !data) throw Object.assign(new Error(data?.error ?? (text.slice(0, 200) || res.statusText)), { status: res.status });
  return data;
}

/** Returns the URL if it is http(s), else null. */
export function safeUrl(url) {
  return typeof url === 'string' && /^https?:\/\//i.test(url) ? url : null;
}

/** A link that opens in a new tab. A URL that is not http(s) gives plain text. */
export function extLink(url, ...children) {
  const href = safeUrl(url);
  return href ? h('a', { href, target: '_blank', rel: 'noopener noreferrer' }, ...children) : h('span', null, ...children);
}

DOMPurify.addHook('afterSanitizeAttributes', (node) => {
  if (node.tagName === 'A') {
    node.setAttribute('target', '_blank');
    node.setAttribute('rel', 'noopener noreferrer');
  }
});

/** The tags that rendered markdown keeps: text formats, code, lists, tables, links, headings and quotes. */
const MARKDOWN_TAGS = ['p', 'br', 'hr', 'strong', 'b', 'em', 'i', 'del', 's', 'sub', 'sup', 'kbd', 'code', 'pre',
  'ul', 'ol', 'li', 'table', 'thead', 'tbody', 'tr', 'th', 'td', 'a', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'blockquote'];

/**
 * An element with the markdown rendered and sanitized.
 * The text comes from an LLM that read untrusted PR text, so only `MARKDOWN_TAGS` stay, with no
 * styles, classes, ids or data attributes: the app uses these to style and find its own elements.
 */
export function markdown(text) {
  const el = h('div', { class: 'md' });
  const html = marked.parse(text ?? '');
  el.innerHTML = DOMPurify.sanitize(html, { ALLOWED_TAGS: MARKDOWN_TAGS, ALLOW_DATA_ATTR: false, FORBID_ATTR: ['style', 'class', 'id'] });
  return el;
}

/**
 * An element with HTML that GitHub rendered, sanitized. Images stay: they are the screenshots of
 * a comment. Data attributes go, as in `markdown`.
 */
export function githubHtml(html) {
  const el = h('div', { class: 'md' });
  el.innerHTML = DOMPurify.sanitize(html ?? '', { FORBID_TAGS: ['style', 'form', 'button'], FORBID_ATTR: ['style'], ALLOW_DATA_ATTR: false });
  return el;
}

/** A short age such as `40m`, `5h` or `12d`. */
export function age(iso, now) {
  if (!iso) return '';
  const min = Math.max(0, (now - Date.parse(iso)) / 60000);
  if (min < 1) return '<1m';
  if (min < 60) return `${Math.floor(min)}m`;
  if (min < 1440) return `${Math.floor(min / 60)}h`;
  return `${Math.floor(min / 1440)}d`;
}

/**
 * A profile picture: `url` if given, else the GitHub picture of the login (only the encoded login
 * goes into that URL). A picture that does not load becomes a circle with the first letter.
 */
export function avatar(login, url) {
  const img = h('img', {
    class: 'av', src: url ?? `https://github.com/${encodeURIComponent(login)}.png?size=40`, alt: '',
    // A sync decode shows a cached picture in the first frame of a new element, so a render does not flicker.
    loading: 'lazy', decoding: 'sync', width: 20, height: 20,
    onerror: () => img.replaceWith(h('span', { class: 'av av-ph', 'aria-hidden': 'true' }, (login[0] ?? '?').toUpperCase())),
  });
  return img;
}

/** A local date as `YYYY-MM-DD`. */
export function shortDate(iso) {
  return iso ? localDate(Date.parse(iso)) : '';
}

/** A local date and time for a tooltip. */
export function stamp(iso) {
  return iso ? new Date(iso).toLocaleString() : '';
}
