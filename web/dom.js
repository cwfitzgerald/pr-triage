// DOM helpers: element creation that never parses strings as HTML, sanitized markdown and time formats.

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

/**
 * An element with the markdown rendered and sanitized. `inline` renders without block elements.
 * The text comes from an LLM that read untrusted PR text, so images and inline styles are removed.
 */
export function markdown(text, inline = false) {
  const el = h(inline ? 'span' : 'div', { class: 'md' });
  const html = inline ? marked.parseInline(text ?? '') : marked.parse(text ?? '');
  el.innerHTML = DOMPurify.sanitize(html, { FORBID_TAGS: ['style', 'form', 'input', 'button', 'img'], FORBID_ATTR: ['style'] });
  return el;
}

/**
 * An element with HTML that GitHub rendered, sanitized. Images stay: they are the screenshots of
 * a comment.
 */
export function githubHtml(html) {
  const el = h('div', { class: 'md' });
  el.innerHTML = DOMPurify.sanitize(html ?? '', { FORBID_TAGS: ['style', 'form', 'button'], FORBID_ATTR: ['style'] });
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
    loading: 'lazy', width: 20, height: 20,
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
