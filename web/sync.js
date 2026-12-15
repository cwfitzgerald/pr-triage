// The sync button and its hover card: the progress of a sync and of the panel fill, the last syncs, the store and the rate limits.

import { h, age, stamp, placeBox } from './dom.js';
import { syncButton, duration, limitText } from './model.js';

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
  for (const b of [btn, $('sync-full')]) b.setAttribute('aria-disabled', String(s.busy));
  btn.classList.toggle('busy', s.busy);
  btn.classList.toggle('indeterminate', s.busy && s.fill == null && s.line == null);
  btn.classList.toggle('warming', s.line != null);
  btn.style.setProperty('--fill', s.fill ?? s.line ?? 0);
  btn.querySelector('.sync-label').textContent = s.label;
  const repos = meta?.repos ?? [];
  const times = repos.map((r) => r.last_sync_at).filter(Boolean).sort();
  const oldest = repos.some((r) => !r.last_sync_at) ? null : times[0];
  $('sync-info').textContent = oldest ? `synced ${age(oldest, Date.now())} ago` : 'not synced';
  const failed = repos.filter((r) => r.last_error);
  $('sync-error').textContent = [failed.length && `sync failed: ${failed.map((r) => r.slug).join(', ')}`, meta?.store?.error && 'store failed']
    .filter(Boolean).join('; ');
  drawCard();
}

const fact = (term, ...value) => [h('dt', null, term), h('dd', null, ...value)];

function drawCard() {
  if (!syncCardOpen() || !meta) return;
  const now = Date.now();
  const ago = (iso) => `${stamp(iso)} (${age(iso, now)} ago)`;
  const p = meta.sync;
  // The result of the last run is one fact, and the time of the last good sync is another.
  const took = (run) => `${run.full ? 'Full' : 'Quick'} sync, ${duration(run.seconds)}, GraphQL cost ${run.cost}`;
  const repos = (meta.repos ?? []).map((r) => h('dl', { class: 'facts' },
    h('dt', { class: 'sync-repo' }, r.slug),
    fact(r.last_error ? 'Last good sync' : 'Last sync', r.last_sync_at ? ago(r.last_sync_at) : 'never'),
    fact('Last full sync', r.last_full_sync_at ? ago(r.last_full_sync_at) : 'never'),
    r.last_error ? fact('Last run', h('span', { class: 'bad sync-error' }, `Failed${r.last_run ? ` (${took(r.last_run)})` : ''}: ${r.last_error}`))
      : r.last_run && fact('Took', took(r.last_run)),
    r.syncing && fact('Now', p?.repo !== r.slug ? 'waiting' : p.total == null ? p.step : `${p.step}: ${p.done} / ${p.total}`)));
  const phase = p && (p.phase === 'git' ? '2 of 2: git steps. The table has the new facts.' : '1 of 2: GitHub reads');
  const l = meta.rate_limits;
  const limits = !l ? fact('Rate limits', 'reading') : l.error ? fact('Rate limits', h('span', { class: 'bad sync-error' }, l.error))
    : [fact('REST', limitText(l.core, now)), fact('GraphQL', limitText(l.graphql, now))];
  const next = h('div', null,
    ...repos,
    h('dl', { class: 'facts' },
      p && fact(`${p.full ? 'Full' : 'Quick'} sync started`, ago(p.started_at)),
      phase && fact('Phase', phase),
      meta.warm && fact('Panel fill', `${meta.warm.done} / ${meta.warm.total ?? '?'} PRs`),
      meta.store && fact('Store', meta.store.at ? `Last cycle ${ago(meta.store.at)}` : 'No cycle yet'),
      meta.store?.error && fact('Store error', h('span', { class: 'bad sync-error' }, meta.store.error)),
      limits));
  // The same text keeps the old nodes, so that a text selection in the card stays.
  if (next.textContent !== card.textContent) card.replaceChildren(...next.childNodes);
}

/** Puts the card below the button, inside the window. */
const place = () => placeBox(card, $('sync'), { width: WIDTH, align: 'right', need: 0 });

/**
 * Opens the card on hover over the sync controls or the card, and on keyboard focus of the button.
 * `onOpen` runs each time the card opens.
 */
export function wireSync(onOpen) {
  // Keyboard focus on either button shows the card.
  const btns = [$('sync'), $('sync-full')];
  const keyed = () => btns.some((b) => b.matches(':focus-visible'));
  const hovered = () => $('sync-box').matches(':hover') || card.matches(':hover');
  function show() {
    clearTimeout(hideTimer);
    if (!meta) return;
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
    el.addEventListener('mouseleave', () => !keyed() && hide(150));
  }
  for (const btn of btns) {
    btn.addEventListener('focus', () => btn.matches(':focus-visible') && show());
    // The focus can go from one button to the other.
    btn.addEventListener('blur', (e) => !btns.includes(e.relatedTarget) && !hovered() && hide(0));
  }
  // Escape hides the card. It ends there only if the card opened at keyboard focus.
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape' || !syncCardOpen()) return;
    if (btns.includes(document.activeElement)) e.preventDefault();
    hide(0);
  });
  window.addEventListener('resize', () => syncCardOpen() && place());
}
