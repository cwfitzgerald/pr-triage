// The sync button and its hover card: the progress of a sync and of the panel fill, the last syncs and the rate limits.

import { h, age, stamp } from './dom.js';
import { syncButton, span, limitText } from './model.js';

const $ = (id) => document.getElementById(id);
const WIDTH = 360;
const card = h('div', { id: 'sync-card', class: 'sync-card', popover: 'manual', role: 'tooltip' });
document.body.append(card);
/** The last `/api/meta` response. */
let meta = null;
let hideTimer;

export const syncCardOpen = () => card.matches(':popover-open');

/** Shows `m`, a `/api/meta` response, on the button, in the toolbar and in the card if it is open. */
export function renderSync(m) {
  meta = m;
  const s = syncButton(meta);
  const btn = $('sync');
  btn.setAttribute('aria-disabled', String(s.busy));
  btn.classList.toggle('busy', s.busy);
  btn.classList.toggle('indeterminate', s.busy && s.fill == null);
  btn.classList.toggle('warming', s.warm != null);
  btn.style.setProperty('--fill', s.fill ?? s.warm ?? 0);
  btn.querySelector('.sync-label').textContent = s.label;
  const repos = meta?.repos ?? [];
  const times = repos.map((r) => r.last_sync_at).filter(Boolean).sort();
  const oldest = repos.some((r) => !r.last_sync_at) ? null : times[0];
  $('sync-info').textContent = oldest ? `synced ${age(oldest, Date.now())} ago` : 'not synced';
  const failed = repos.filter((r) => r.last_error);
  $('sync-error').textContent = failed.length ? `sync failed: ${failed.map((r) => r.slug).join(', ')}` : '';
  drawCard();
}

const fact = (term, ...value) => [h('dt', null, term), h('dd', null, ...value)];

function drawCard() {
  if (!syncCardOpen() || !meta) return;
  const now = Date.now();
  const ago = (iso) => `${stamp(iso)} (${age(iso, now)} ago)`;
  const p = meta.sync;
  const repos = (meta.repos ?? []).map((r) => h('dl', { class: 'facts' },
    h('dt', { class: 'sync-repo' }, r.slug),
    fact('Last sync', r.last_sync_at ? ago(r.last_sync_at) : 'never'),
    r.last_run && fact('Took', `${span(r.last_run.seconds)}, GraphQL cost ${r.last_run.cost}`),
    r.syncing && fact('Now', p?.repo !== r.slug ? 'waiting' : p.total == null ? p.step : `${p.step}: ${p.done} / ${p.total}`),
    r.last_error && fact('Error', h('span', { class: 'bad sync-error' }, r.last_error))));
  const l = meta.rate_limits;
  const limits = !l ? fact('Rate limits', 'reading') : l.error ? fact('Rate limits', h('span', { class: 'bad sync-error' }, l.error))
    : [fact('REST', limitText(l.core, now)), fact('GraphQL', limitText(l.graphql, now))];
  const next = h('div', null,
    ...repos,
    h('dl', { class: 'facts' },
      p && fact('Sync started', ago(p.started_at)),
      meta.warm && fact('Panel fill', `${meta.warm.done} / ${meta.warm.total ?? '?'} PRs`),
      limits));
  // The same text keeps the old nodes, so that a text selection in the card stays.
  if (next.textContent !== card.textContent) card.replaceChildren(...next.childNodes);
}

/** Puts the card below the button, inside the window. */
function place() {
  const a = $('sync').getBoundingClientRect();
  const vw = document.documentElement.clientWidth;
  const w = Math.min(WIDTH, vw - 16);
  Object.assign(card.style, {
    width: `${w}px`,
    left: `${Math.max(8, Math.min(a.right - w, vw - w - 8))}px`,
    top: `${a.bottom + 4}px`,
    maxHeight: `${window.innerHeight - a.bottom - 12}px`,
  });
}

/**
 * Opens the card on hover over the sync controls or the card, and on keyboard focus of the button.
 * `onOpen` runs each time the card opens.
 */
export function wireSync(onOpen) {
  const btn = $('sync');
  const hovered = () => $('sync-box').matches(':hover') || card.matches(':hover');
  function show() {
    clearTimeout(hideTimer);
    if (!syncCardOpen()) {
      card.showPopover();
      onOpen();
    }
    place();
    drawCard();
  }
  function hide(delay) {
    clearTimeout(hideTimer);
    hideTimer = setTimeout(() => syncCardOpen() && card.hidePopover(), delay);
  }
  for (const el of [$('sync-box'), card]) {
    el.addEventListener('mouseenter', show);
    // A short delay lets the pointer move from the button to the card.
    el.addEventListener('mouseleave', () => !btn.matches(':focus-visible') && hide(150));
  }
  btn.addEventListener('focus', () => btn.matches(':focus-visible') && show());
  btn.addEventListener('blur', () => !hovered() && hide(0));
  document.addEventListener('keydown', (e) => e.key === 'Escape' && syncCardOpen() && hide(0));
  window.addEventListener('resize', () => syncCardOpen() && place());
}
