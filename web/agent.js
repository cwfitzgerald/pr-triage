// The saved AI review, its conversation, and the replies to its findings.

import { agentThreads, agentSources, noteTarget, plural, sameConversation } from './model.js';
import { replyEditor, appendReview } from './review.js';
import { age, h, markdown, placeBox, postJson, stamp } from './dom.js';

/** The words of a turn status that is not `done`. */
const STATUS = { running: 'Running', failed: 'Failed', cancelled: 'Stopped' };

/** The browser keeps the last model and thinking level of a started review. */
const MODEL_KEY = 'pr-triage.ai-model';
const EFFORT_KEY = 'pr-triage.ai-effort';

/** Drag the left edge of the panel. The width limit follows the review dialog. */
function resizeHandle() {
  const key = 'pr-triage.codex-width';
  const grip = h('div', { class: 'agent-grip', role: 'separator', tabindex: 0,
    'aria-label': 'Resize review panel', 'aria-orientation': 'vertical',
    title: 'Drag to resize. Double-click to reset. Left and right arrows also resize.' });
  const panel = document.getElementById('panel');
  let start;
  function size(width) {
    const max = panel.clientWidth <= 1100 ? Math.floor(panel.clientWidth * 0.9) : panel.clientWidth - 650;
    const min = Math.min(280, max);
    const value = Math.max(min, Math.min(max, width));
    grip.parentElement.style.width = value + 'px';
    grip.setAttribute('aria-valuemin', min);
    grip.setAttribute('aria-valuemax', max);
    grip.setAttribute('aria-valuenow', value);
    grip.setAttribute('aria-valuetext', value + ' pixels');
    return value;
  }
  function save(width) {
    localStorage.setItem(key, size(width));
  }
  grip.onpointerdown = (e) => {
    if (e.button !== 0 || !e.isPrimary) return;
    grip.setPointerCapture(e.pointerId);
    start = e.clientX + grip.parentElement.offsetWidth;
  };
  grip.onpointermove = (e) => {
    if (grip.hasPointerCapture(e.pointerId)) size(start - e.clientX);
  };
  grip.onpointerup = (e) => {
    if (grip.hasPointerCapture(e.pointerId)) save(start - e.clientX);
  };
  grip.ondblclick = () => save(320);
  grip.onkeydown = (e) => {
    if (!['ArrowLeft', 'ArrowRight'].includes(e.key)) return;
    e.preventDefault();
    save(grip.parentElement.offsetWidth + (e.key === 'ArrowLeft' ? 32 : -32));
  };
  // The toolbar follows the full width of this dialog, including changes to maximized mode.
  const observer = new ResizeObserver(() => {
    if (!grip.isConnected) observer.disconnect();
    else if (panel.clientWidth) size(Number(localStorage.getItem(key)) || 320);
  });
  queueMicrotask(() => {
    if (grip.isConnected) observer.observe(grip.closest('.tab-diff').querySelector('.dcommits'));
  });
  return grip;
}

/**
 * Builds the agent rail. `jump` finds a finding's line; `redraw` updates its diff markers. `record`
 * is the panel record, whose `showAgent` keeps the rail open over a diff read.
 */
export function makeAgent(row, data, jump, redraw, rv, record) {
  const url = `api/agent/${row.repo}/${row.number}`;
  const button = (text, onclick, attrs = {}) => h('button', { type: 'button', onclick, ...attrs }, text);
  const notes = new Map();
  let navigation = 0;
  const draftKey = () => `pr-triage.agent.${row.repo}#${row.number}.${review?.id ?? (session?.head ?? data.head) + (session?.merge_base ?? data.merge_base)}`;
  /** The browser keeps the AI queue and the message of each review or chat, with no expiry. */
  function saveDrafts() {
    try {
      const key = draftKey();
      if (notes.size || message.value) {
        localStorage.setItem(key, JSON.stringify({ notes: [...notes], message: message.value }));
      } else localStorage.removeItem(key);
    } catch {
      error = 'Keep this panel open. The browser could not save your AI queue.';
    }
  }
  function loadDrafts() {
    notes.clear();
    message.value = '';
    try {
      const saved = JSON.parse(localStorage.getItem(draftKey()));
      if (!saved) return;
      message.value = saved.batchEdit?.text ?? saved.message;

      for (const [key, note] of saved.notes ?? []) {
        if (!note.id && !note.target) note.target = noteTarget(note.label);
        notes.set(key, { ...note, id: key });
      }
      const replies = new Map(saved.replies);
      for (const i of saved.selected ?? replies.keys()) {
        if (findings[i]) notes.set(fid(i), { ...findingSource(i), question: replies.get(i) ?? '' });
      }
    } catch {
      error = 'Could not restore the AI queue.';
    }
  }
  let turns = [], findings = [], review = null, session = null, loaded = false, busy = false, timer = null;
  let generation = 0, history = '', error = '', requested = url;
  const latest = () => turns.at(-1);
  const stale = (turn) => turn && (turn.head !== data.head || turn.merge_base !== data.merge_base);
  const running = () => turns.some((turn) => turn.status === 'running');
  const canReply = () => loaded && !busy && !running();
  // The server sends the full command output only for the turns whose Activity is open.
  const turnsUrl = () => {
    const ids = [...conversation.querySelectorAll('details[open]')].map((el) => el.dataset.key)
      .filter((key) => key && !key.includes(':'));
    return ids.length ? `${url}?events=${ids.join(',')}` : url;
  };
  const hasReview = () => review?.status === 'done' && !stale(review);
  const writable = () => !stale(session) && (!review || hasReview());
  const inSession = (t) => sameConversation(session, t);
  const replyAction = () => hasReview() ? 'reply' : 'ask';
  const location = (finding) => finding.path && finding.line != null ? `${finding.path}:${finding.line}` : finding.path || 'General finding';
  const hasLine = (finding) => finding.path && Number.isInteger(finding.line) && finding.line > 0;
  const state = h('span', { class: 'muted', role: 'status' });
  const failure = h('p', { class: 'bad agent-error', role: 'alert', hidden: true });
  const retry = button('Reload conversation', () => poll(), { hidden: true });
  const list = h('div', { class: 'agent-findings' });
  const conversation = h('div', { class: 'agent-conversation' });
  const message = h('textarea', {
    rows: 2, 'aria-label': 'Message to the AI', onkeydown: (e) => {
      if (e.key === 'Enter' && (e.ctrlKey || e.metaKey) && !e.isComposing) {
        e.preventDefault();
        send.click();
      }
    }, oninput: () => { saveDrafts(); update(); },
  });
  const send = button('Send', () => submit(replyAction(), message.value.trim()), { class: 'primary' });
  const toggle = button('AI review', () => setRail(rail.hidden), { 'aria-pressed': 'false' });
  const begin = button('Start AI review…', configure);
  const again = button('New AI review…', configure);
  const models = { 'gpt-6-astra': 'Astra', 'gpt-6-sol': 'Sol', opus: 'Opus', fable: 'Fable' };
  const model = h('select', null, Object.entries(models).map(([value, name]) =>
    h('option', { value }, `${value.startsWith('gpt-') ? 'Codex' : 'Claude'} · ${name}`)));
  const effort = h('select', null, ['Low', 'Medium', 'High', 'XHigh', 'Max'].map((level) =>
    h('option', { value: level.toLowerCase() }, level)));
  const retained = h('p', null, 'This starts a separate session. Your current findings stay in review history.');
  const confirm = h('section', { class: 'agent-pop', popover: 'auto', 'aria-label': 'New AI review' },
    h('div', { class: 'agent-heading' }, h('strong', null, 'AI review of the full PR')),
    h('div', { class: 'agent-settings' }, h('label', null, 'Model ', model), h('label', null, 'Thinking ', effort)),
    retained,
    h('div', { class: 'agent-actions' }, button('Cancel', hide, { autofocus: true }),
      // The start hides the button that opened this box, so the focus goes to the rail toggle.
      button('Start AI review', () => {
        try {
          localStorage.setItem(MODEL_KEY, model.value);
          localStorage.setItem(EFFORT_KEY, effort.value);
        } catch {
          // The review starts also if the browser cannot keep the choice.
        }
        hide();
        setRail(true);
        toggle.focus();
        submit('start', '');
      }, { class: 'primary' })));

  function configure(event) {
    hide();
    // A browser that blocks site data throws on each access to localStorage.
    const stored = (key) => {
      try {
        return localStorage.getItem(key);
      } catch {
        return null;
      }
    };
    // A stored value that is no longer an option leaves the select empty.
    model.value = stored(MODEL_KEY) ?? review?.model ?? 'gpt-6-astra';
    if (!model.value) model.value = 'gpt-6-astra';
    effort.value = stored(EFFORT_KEY) ?? 'medium';
    if (!effort.value) effort.value = 'medium';
    retained.hidden = !review;
    confirm.showPopover();
    placeBox(confirm, event.currentTarget, { width: 380, align: 'right' });
  }

  let picked = null;
  const reviews = h('select', { 'aria-label': 'Review history', onchange: () => {
    picked = Number(reviews.value);
    apply({ turns });
    scroll.scrollTop = 0;
  } });
  const remove = button('Delete…', () => {
    if (rv.busy) return rv.ctx.flash('Wait for the pending change to finish.');
    if (window.confirm(`Delete review #${review.id} by ${modelName(review)}? This removes its findings, conversation and drafts from this app. GitHub stays unchanged.`)) {
      submit('delete', '');
    }
  }, { class: 'bad' });
  const reviewBar = h('div', { class: 'agent-reviews' }, reviews, remove);
  const cancel = button('Stop AI review', () => submit('cancel', ''), { hidden: true });
  const batch = button('AI queue · 0', () => {
    hide();
    setRail(true);
    message.focus();
  }, { class: 'primary', hidden: true });
  const tray = h('div', { class: 'agent-tray' });
  const draftSelected = button('Send and draft comments', () => {
    const instruction = 'Draft one concise GitHub comment for the author per thread. Use our discussion and omit private notes.';
    submit(replyAction(), [instruction, message.value.trim()].filter(Boolean).join('\n'));
  }, { title: 'Ask for editable drafts. Nothing is posted.' });
  const recipient = h('strong');
  const context = h('div', { class: 'agent-context muted' });
  const nextDraft = h('div', { class: 'agent-next' });
  const scroll = h('div', { class: 'agent-scroll' }, failure, retry, list, conversation);
  const compose = h('div', { class: 'agent-compose' }, recipient, context, tray, message,
    h('div', { class: 'agent-actions' }, draftSelected, send));
  const closed = h('p', { class: 'muted agent-caption', hidden: true },
    'This conversation is about an older diff. Select the current diff in the history, or start a new AI review.');
  const rail = h('aside', { class: 'agent-rail', 'aria-label': 'AI review', hidden: true }, resizeHandle(),
    h('div', { class: 'agent-heading' }, h('strong', null, 'AI review'), state, again,
      button('↻', () => poll(), { 'aria-label': 'Reload AI conversation' }),
      button('×', () => setRail(false), { 'aria-label': 'Hide AI review' })),
    reviewBar, nextDraft, scroll, compose, closed);
  const popup = h('section', { class: 'agent-pop agent-comment', popover: 'auto', 'aria-label': 'Private thread' });
  const popups = [popup, confirm];
  const modelName = (turn) => models[turn?.model] ?? 'Astra';
  const destination = () => review ? `${modelName(review)} · Review #${review.id}` : 'Astra';

  const fid = (i) => 'finding:' + (i + 1);
  function findingSource(i) {
    const f = findings[i];
    return { id: fid(i), label: '#' + (i + 1) + ' · ' + location(f), text: f.title + '\n' + f.text,
      target: hasLine(f) ? { path: f.path, line: f.line, side: 'RIGHT' } : undefined };
  }

  function ask(source, text, route) {
    if (!loaded || busy || !writable()) throw new Error('This conversation is unavailable.');
    const id = source.id ?? source.label;
    if (route === 'batch') notes.set(id, { ...source, id, question: text.trim() });
    else notes.delete(id);
    saveDrafts();
    refreshComments();
    renderTray();
    update();
    if (route === 'batch') {
      rv.showDiff();
      setRail(true);
    }
  }

  /** True if the source has a queued question and the user keeps it. Each removal of text asks first. */
  const keepQueued = (id) => !!notes.get(id)?.question && !window.confirm('Remove the queued reply?');

  function hide() {
    const open = popups.filter((el) => el.matches(':popover-open'));
    if (open.length) navigation++;
    for (const el of open) el.hidePopover();
    return open.length > 0;
  }

  function setRail(show) {
    if (!show && rail.contains(document.activeElement)) toggle.focus();
    rail.hidden = !show;
    record.showAgent = show;
    toggle.setAttribute('aria-pressed', String(show));
    if (!show) { navigation++; hide(); }
  }

  function work(turn) {
    if (turn.action === 'start') return 'Reviewing PR…';
    if (turn.action === 'draft') return 'Drafting comments…';
    return 'Replying…';
  }

  function update() {
    const active = running();
    begin.disabled = again.disabled = !canReply();
    reviews.disabled = busy;
    remove.hidden = !review;
    remove.disabled = !canReply();
    begin.hidden = active || !!review;
    again.hidden = !review;
    tray.inert = busy;
    reviewBar.hidden = !session;
    cancel.hidden = !active;
    if (active) cancel.textContent = `Stop ${modelName(latest())}`;
    cancel.disabled = busy;
    const count = notes.size;
    const hasText = message.value.trim() || (count && [...notes.values()].every(n => n.question?.trim()));
    send.disabled = !canReply() || !writable() || !hasText;
    send.title = !loaded ? 'Loading…' : busy ? 'Saving…' : running() ? 'Wait for the run to end.'
      : !hasText ? 'Write a message, or a question for each queued item.' : 'Ctrl/⌘ + Enter';
    message.disabled = !loaded || busy || !writable();
    batch.hidden = !count;
    batch.disabled = busy;
    batch.textContent = 'AI queue · ' + count;
    draftSelected.hidden = !count;
    draftSelected.disabled = !canReply() || !writable();
    recipient.textContent = count ? 'Queued for ' + destination() + ' · ' + count : 'Private chat · ' + destination();
    context.textContent = count && !hasText ? 'Add a message for the queue or request drafts.' : '';
    send.textContent = 'Send to ' + modelName(review);
    compose.hidden = !loaded || !writable();
    closed.hidden = !loaded || !stale(session);
    message.placeholder = count ? 'Instructions for all queued items…' : 'Write a message…';
    message.title = 'Ctrl/⌘ + Enter to send';
    toggle.textContent = `AI review${active ? ' · Running' : findings.length ? ` · ${findings.length}` : ''}`;
    state.textContent = !loaded ? 'Loading…' : busy ? 'Saving…' : active ? `${work(latest())} ${age(latest().created_at, Date.now())}`
      : stale(session) ? 'Older diff' : '';
    failure.textContent = error;
    failure.hidden = !error;
    retry.hidden = !error || busy;
    list.querySelectorAll('[data-finding]').forEach((el) => {
      const check = el.parentElement.querySelector('input');
      check.checked = notes.has(fid(Number(el.dataset.finding)));
      check.disabled = !writable() || busy;
    });
  }

  function renderFindings() {
    const stopped = ['failed', 'cancelled'].includes(review?.status);
    const general = turns.findLast(t => inSession(t) && t.status === 'done' && t.summary);
    list.replaceChildren(...[general && h('div', { class: 'agent-caption' },
        button('General feedback ↗', () => openThread('general:' + general.id), { class: 'link' }),
        h('div', { class: 'agent-overview' }, general.summary)),
      review && h('div', { class: 'agent-section-title' },
        `Findings · ${findings.length}`),
      stopped && h('div', { class: 'bad agent-caption' },
        review.status === 'failed' ? `Review failed${review.error ? ': ' + review.error.split('\n', 1)[0] : ''} ` : 'Review stopped ',
        button('Start again', configure)),
      ...findings.map((finding, i) => button('', () => openThread(fid(i)), {
        class: 'agent-finding', 'data-finding': i, title: location(finding),
      })).map((el, i) => {
        const finding = findings[i];
        el.append(h('span', null, `${i + 1}. ${finding.title}`),
          h('small', { class: 'muted' }, `${finding.severity} · ${location(finding)}`));
        const check = h('input', { type: 'checkbox', 'aria-label': `Add finding ${i + 1} to the AI queue`, onchange: () => {
          if (!check.checked && keepQueued(fid(i))) check.checked = true;
          else ask(findingSource(i), '', check.checked ? 'batch' : 'remove');
        } });
        return h('div', { class: 'agent-choice' }, check, el);
      }),
      !findings.length && !stopped && h('p', { class: 'muted agent-caption' }, !review ? (session ? '' : 'Ask a question below or start a full review.')
        : review.status === 'running' ? 'The AI is reviewing this diff.' : 'No findings.')].filter(Boolean));
  }

  function renderConversation() {
    const open = new Map([...conversation.querySelectorAll('details[open]')].map((el) =>
      [el.dataset.key, el.querySelector(':scope > pre')?.scrollTop]));
    const atBottom = !open.size && scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 40;
    const focused = conversation.contains(document.activeElement)
      && document.activeElement.closest('details')?.dataset.key;
    const fold = (key, title, children, ontoggle) => h('details', { 'data-key': key, open: open.has(key), ontoggle },
      h('summary', null, title), children);
    conversation.replaceChildren(...turns.filter(inSession).map((turn) => {
      const messages = [], activity = [], status = [];
      let count = 0;
      const detail = (id, label, text) => fold(`${turn.id}:${id}`, label, h('pre', null, text));
      if (turn.prompt) activity.push(detail('prompt', 'Prompt sent this turn', turn.prompt));
      for (const [i, event] of turn.events.entries()) {
        if (event.kind === 'tool' && event.title && event.title !== 'Command') {
          activity.push(detail(i, event.title, event.text));
        } else if (event.kind === 'tool') {
          count++;
          const command = event.text.split('\n', 1)[0].replace(/^\/\S*sh -c ['"]?(.*?)['"]?$/, '$1');
          activity.push(detail(i, command || 'Command', event.text));
        } else if (event.kind === 'status') {
          status.push(event.text);
        } else if (event.text.trimStart().startsWith('{') && /"(findings|drafts|responses)"/.test(event.text)) {
          activity.push(detail(i, 'Raw response', event.text));
        } else if (event.text !== turn.summary) {
          messages.push(h('div', { class: 'agent-event' }, markdown(event.text)));
        }
      }
      if (status.length) activity.push(detail('status', 'Run status', status.join('\n')));
      const label = count ? `Activity · ${count} command${count === 1 ? '' : 's'}` : 'Activity';
      const [userText, ...sources] = turn.message.split(agentSources);
      return h('section', { class: 'agent-turn' },
        (turn.message || turn.threads?.length || turn.action === 'draft') && h('div', { class: 'agent-prompt' },
          h('strong', null, turn.action === 'draft' ? 'You · Draft comments' : 'You'), userText && h('p', null, userText),
          (turn.threads ?? []).map(t => receipt(t.id, t.label, turn.id)),
          sources.length > 0 && detail('sources', 'Attached sources', sources.join(agentSources))),
        h('div', { class: 'agent-turn-heading' },
          h('strong', null, turn.action === 'start' ? `${modelName(turn)} · PR review` : modelName(turn)),
          h('span', { class: 'muted', title: stamp(turn.created_at) },
            turn.status === 'running' ? work(turn) : turn.status !== 'done' ? STATUS[turn.status] : turn.action === 'start' ? `${turn.effort ?? ''} · ${turn.head.slice(0, 7)}` : '')),
        turn.status === 'done' && (turn.responses ?? []).map(r => [
          receipt(r.id, 'Responded to ' + shortLabel(r.id), turn.id),
          r.draft?.trim() && receipt(r.id, 'Drafted comment for ' + shortLabel(r.id), turn.id, true)]),
        turn.status === 'done' && turn.drafts.map(d =>
          receipt(fid(d.finding - 1), 'Drafted comment for #' + d.finding, turn.id, true)),
        messages, turn.summary && h('div', { class: 'agent-answer' }, markdown(turn.summary)),
        turn.error && h('p', { class: 'bad' }, turn.error),
        ['failed', 'cancelled'].includes(turn.status) && (turn.message || turn.threads?.length) && writable()
          && button('Restore to composer', () => restore(turn)),
        activity.length > 0 && fold(String(turn.id), label, activity,
          (e) => e.target.open && turnsUrl() !== requested && poll()));
    }));
    for (const pre of conversation.querySelectorAll('details[open] > pre')) {
      pre.scrollTop = open.get(pre.parentElement.dataset.key) || 0;
    }
    if (focused) conversation.querySelector(`details[data-key="${CSS.escape(focused)}"] > summary`)?.focus();
    if (atBottom && !rail.hidden) {
      scroll.scrollTop = latest()?.action === 'start' && !running() ? 0 : scroll.scrollHeight;
    }
  }

  /** Puts the message and the queue of a turn that did not finish back in the composer. */
  function restore(turn) {
    for (const t of turn.threads ?? []) if (!notes.has(t.id)) notes.set(t.id, t);
    if (!message.value.includes(turn.message)) message.value = [message.value.trim(), turn.message].filter(Boolean).join('\n\n');
    saveDrafts();
    refreshComments();
    renderTray();
    update();
    message.focus();
  }

  function apply(out) {
    const previous = session?.id;
    const previousTurn = latest()?.id;
    const wasStarting = review?.status === 'running';
    turns = out.turns;
    const sessions = [];
    for (const t of turns) {
      if (t.action === 'start' || (t.action === 'ask' && !sessions.some((s) => sameConversation(s, t)))) sessions.push(t);
    }
    if (sessions.length && !sessions.some((t) => t.action === 'ask' && !stale(t))) {
      sessions.push({ action: 'ask', id: 0, head: data.head, merge_base: data.merge_base });
    }
    const currentReview = sessions.findLast((t) => t.action === 'start' && t.status === 'done' && !stale(t));
    const attempt = latest();
    rv.ctx.agentChanged(row, ['failed', 'cancelled'].includes(attempt?.status) && currentReview ? currentReview : attempt);
    if (wasStarting && currentReview && ['cancelled', 'failed'].includes(sessions.find((t) => t.id === previous)?.status)) {
      picked = currentReview.id;
      rv.ctx.flash(`Review #${previous} stopped. See review history for details.`);
    }
    session = sessions.find((t) => t.id === picked) ?? sessions.find((t) => t.status === 'running')
      ?? currentReview ?? sessions.findLast((t) => t.id && !stale(t)) ?? sessions.at(-1);
    review = session?.action === 'start' ? session : null;
    const switched = !loaded || previous !== session?.id;
    loaded = true;
    findings = review?.findings ?? [];
    reviews.replaceChildren(...sessions.map((t) => h('option', { value: t.id },
      (t.action === 'ask' ? 'Chat · Astra' : `Review #${t.id} · ${modelName(t)}${t.status === 'done' ? '' : ' · ' + STATUS[t.status].toLowerCase()}`)
      + (stale(t) ? ' · older diff' : '') + (t.id ? ' · ' + stamp(t.created_at) : ' · current diff'))));
    if (session) {
      reviews.value = String(session.id);
      picked = session.id;
    }
    if (switched) {
      navigation++;
      loadDrafts();
      hide();
      for (const el of rail.closest('#panel')?.querySelectorAll('.reply-route') ?? []) el.refresh();
    }
    const nextHistory = JSON.stringify(turns);
    if (history !== nextHistory || switched) {
      const activityOnly = !switched && running() && previousTurn === latest()?.id;
      history = nextHistory;
      if (!activityOnly) {
        renderFindings();
        redraw();
        refreshComments();
        renderTray();
      }
      renderConversation();
    }
    update();
  }

  function schedule() {
    clearTimeout(timer);
    if (rail.isConnected && running()) timer = setTimeout(poll, 1500);
  }

  async function poll() {
    if (!rail.isConnected || busy) return;
    clearTimeout(timer);
    const mine = ++generation;
    try {
      requested = turnsUrl();
      const res = await fetch(requested);
      const out = await res.json();
      if (!res.ok) throw new Error(out.error ?? res.statusText);
      if (mine !== generation || !rail.isConnected) return;
      error = '';
      apply(out);
    } catch (e) {
      if (mine !== generation || !rail.isConnected) return;
      error = e.message;
      update();
    } finally {
      if (mine === generation) schedule();
    }
  }

  async function submit(action, text) {
    if (busy || (action !== 'cancel' && !canReply())) return;
    if ((action === 'reply' || action === 'ask') && !text && !notes.size) return;
    busy = true;
    error = '';
    ++generation;
    clearTimeout(timer);
    update();
    try {
      requested = turnsUrl();
      const out = await postJson(requested, { action, head: data.head, merge_base: data.merge_base,
        ...(action === 'start' && { model: model.value, effort: effort.value }),
        ...(['reply', 'ask'].includes(action) && notes.size && { threads: agentThreads(notes.values()) }),
        message: text, turn: latest()?.id ?? null, review_id: ['reply', 'draft', 'delete'].includes(action) ? review.id : undefined });
      if (action === 'delete') {
        localStorage.removeItem(draftKey());
        for (const t of turns.filter(inSession)) {
          for (const [key] of rv.drafts('ai:' + t.id + ':')) rv.setDraft(key, '');
        }
        picked = null;
      }
      if (action === 'start' || (action === 'ask' && !session?.id)) picked = out.turns.at(-1).id;
      if (action === 'reply' || action === 'ask') {
        notes.clear();
        message.value = '';
        hide();
        saveDrafts();
        if (rail.isConnected) {
          rv.showDiff();
          setRail(true);
        }
      }
      if (rail.isConnected) {
        apply(out);
        renderTray();
        if (['reply', 'ask', 'draft'].includes(action)) scroll.scrollTop = scroll.scrollHeight;
      }
      return true;
    } catch (e) {
      if (rail.isConnected) error = e.message;
    } finally {
      busy = false;
      if (rail.isConnected) update();
      schedule();
    }
  }

  // Match replies to their original comment even when the model changes the order.
  const threads = new Map();
  function collectThreads() {
    threads.clear();
    function add(source) {
      if (!threads.has(source.id)) threads.set(source.id, { source, entries: [] });
      return threads.get(source.id).entries;
    }
    findings.forEach((f, i) => add(findingSource(i)).push({ body: f.text, title: f.title, turn: review }));
    for (const turn of turns.filter(inSession)) {
      if (turn.status === 'done' && turn.summary) {
        add({ id: 'general:' + turn.id, label: 'General feedback', text: turn.summary })
          .push({ body: turn.summary, turn });
      }
      for (const source of turn.threads ?? []) {
        const entries = add(source);
        if (source.question) entries.push({ turn, body: source.question, mine: true });
        const response = turn.responses?.find(r => r.id === source.id);
        if (!response || turn.status !== 'done') continue;
        entries.push({ turn, body: response.body });
        if (response.draft?.trim()) entries.push({ turn, body: response.draft, key: 'ai:' + turn.id + ':' + encodeURIComponent(source.id) });
      }
      for (const d of turn.drafts) {
        threads.get(fid(d.finding - 1))?.entries.push({ turn, body: d.body, key: 'ai:' + turn.id + ':' + turn.created_at + ':' + d.finding });
      }
    }
    for (const n of notes.values()) add(n);
  }

  const shortLabel = id => {
    const label = threads.get(id)?.source.label ?? id;
    return id.startsWith('finding:') ? label.split(' · ')[0] : label;
  };
  const receipt = (id, label, turn, draft = false) => button(label,
    () => openThread(id, null, turn, draft), { class: 'link agent-receipt' });

  function reveal(el, turn, draft) {
    if (!el) return;
    for (let node = el; node; node = node.parentElement) if (node.tagName === 'DETAILS') node.open = true;
    const item = turn && el.querySelector('[data-response="' + turn + '"]' + (draft ? '.proposal' : ''));
    const target = item || el;
    target.scrollIntoView({ block: 'nearest' });
    if (item) item.animate([{ background: 'var(--open)' }, { background: 'transparent' }], 1200);
  }

  function showDiscussion(id, turn, draft) {
    const el = rail.closest('#panel').querySelector('.disc [data-private="' + CSS.escape(id) + '"]');
    if (!el || el.closest('.disc.no-threads > .thread')) return false;
    rv.showDiscussion();
    reveal(el, turn, draft);
    return true;
  }

  async function openThread(id, anchor = null, turn, draft) {
    const t = threads.get(id);
    if (!t) return;
    hide();
    const request = ++navigation;
    const { target } = t.source;
    if (!anchor && !t.source.thread && target?.side === 'RIGHT' && !target.commit && !stale(session)) {
      rv.showDiff();
      try { anchor = await jump(target); }
      catch (e) { rv.ctx.flash(e.message); }
    }
    if (!rail.isConnected || request !== navigation || !threads.has(id)) return;
    if (!anchor && showDiscussion(id, turn, draft)) return;
    if (anchor && rail.parentElement.clientWidth <= 1100) setRail(false);
    popup.replaceChildren(card(threads.get(id), true));
    popup.showPopover();
    placeBox(popup, anchor?.isConnected ? anchor : toggle, { width: 540, need: 340 });
    // The browser puts the focus back where it was when the popup closes.
    popup.querySelector('button').focus({ preventScroll: true });
    reveal(popup.firstChild, turn, draft);
  }

  function routes(source) {
    if (!writable() || row.state !== 'open' || rv.row.head_sha !== data.head) return {};
    if (source.thread) {
      const thread = rv.data?.items.find(t => t.kind === 'thread' && t.id === source.thread);
      return thread?.can_reply ? { send: body => rv.post('reply', { thread: thread.id, body }) } : {};
    }
    if (source.target) {
      if (source.target.commit !== undefined) return {};
      const revision = { head: data.head, merge_base: data.merge_base };
      return { info: () => revision, send: body => rv.post('thread', { ...revision, ...source.target, body }) };
    }
    return { send: body => appendReview(rv, body), post: body => rv.post('comment', { body }), label: 'Add to review summary' };
  }

  function card(t, floating = false, attached = false) {
    const { source, entries } = t;
    const { id, label } = source;
    const el = h('section', { class: 'dc ai-thread', 'data-private': id },
      h('div', { class: 'dc-head' }, h('strong', null, label),
        h('span', { class: 'spacer' }), h('span', { class: 'chip draft' }, 'Private · ' + destination()),
        floating && button('×', hide, { 'aria-label': 'Close thread' })));
    if (!attached && !id.startsWith('finding:') && !id.startsWith('general:')) {
      el.append(h('pre', { class: 'dc-hunk' }, source.text));
    }
    const route = routes(source);
    const actions = h('div', { class: 'dc-answer' });
    const replyKey = 'ai:' + (session?.id ?? data.head) + ':reply:' + encodeURIComponent(id);
    function edit(entry, host = actions, focus = true) {
      const key = entry?.key ?? replyKey;

      if (entry && rv.draft(key)?.disposition) {
        refreshComments();
        return;
      }
      const ed = replyEditor(rv, key, source, {
        ...route, ai: !entry, initial: entry?.body, back: () => !entry && actions.querySelector('.reply-btn')?.focus(), close: () => {
          if (!host.isConnected) return;
          if (entry) host.replaceWith(proposal(entry));
          else controls();
        },
        extra: entry ? [button('Save draft', () => {
          if (!ed.area.value.trim()) return ed.area.focus();
          rv.setDraft(key, ed.area.value);
          refreshComments();
        })] : [],
        onSuccess: (status, body) => {
          if (entry) rv.setDraft(key, body, { disposition: status === 'posted' ? 'Posted' : 'Added' });
          if (status !== 'queued') refreshComments();
        },
      });
      host.replaceChildren(ed);
      if (focus) ed.area.focus();
      return ed;
    }
    function proposal(entry) {
      const saved = rv.draft(entry.key);
      const done = saved?.disposition;
      const box = h('div', { class: 'dc-reply proposal', 'data-response': entry.turn.id },
        h('div', { class: 'dc-head' }, h('b', null, modelName(entry.turn)),
          h('span', { class: 'chip draft' }, done ?? 'Private draft')),
        !done && markdown(saved?.text ?? entry.body),
        !done && !route.send && h('p', { class: 'muted' }, 'This thread has no current GitHub target.'),
        !done && writable() && h('div', { class: 'agent-actions' },
          button('Discard', () => {
            if (!window.confirm('Discard this private draft?')) return;
            rv.setDraft(entry.key, saved?.text ?? entry.body, { disposition: 'Discarded' });
            refreshComments();
          }, { class: 'link' }),
          button('Edit', () => edit(entry, box)),
          route.send && button(route.label ?? 'Add to review', () => edit(entry, box)?.addToReview()),
          route.send && button('Post comment…', () => edit(entry, box)?.previewPost())));
      return box;
    }
    for (const entry of entries) {
      if (entry.key) el.append(proposal(entry));
      else el.append(h('div', { class: 'dc-reply', 'data-response': !entry.mine && entry.turn.id },
        h('div', { class: 'dc-head' }, h('b', null, entry.mine ? 'You' : modelName(entry.turn)),
          h('span', { class: 'muted' }, stamp(entry.turn.created_at)),
          entry.mine && entry.turn.status !== 'done' && STATUS[entry.turn.status]),
        entry.title && h('strong', null, entry.title), markdown(entry.body)));
    }
    function controls() {
      const queued = notes.get(id);
      actions.replaceChildren(...[queued && h('p', null, 'Queued · ', queued.question || 'Attached to message'),
        button(queued ? 'Edit queued reply' : 'Reply…', () => edit(), { class: 'reply-btn' }),
        !queued && !entries.some(e => e.key && !rv.draft(e.key)?.disposition) && button('Queue draft request', () => ask(source, 'Draft a comment for the author.', 'batch'), { class: 'link' }),
        queued && button('Remove', () => keepQueued(id) || ask(source, '', 'remove'), { class: 'link' })].filter(Boolean));
      return actions;
    }
    // A rebuild keeps a reply that did not send open, as the reply fields of the discussion do.
    if (writable()) {
      if (rv.draft(replyKey)) edit(undefined, actions, false);
      else controls();
      el.append(actions);
    }
    return el;
  }

  function attach(slot) {
    const t = threads.get(slot.dataset.aiSource);
    slot.replaceChildren(...(t ? [card(t, false, true)] : []));
  }

  function refreshComments() {
    collectThreads();
    const panel = rail.closest('#panel');
    if (!panel) return;
    const disc = panel.querySelector('.ai-discussion');
    const attached = new Set();
    for (const slot of panel.querySelectorAll('[data-ai-source]')) {
      if (slot.closest('.disc')) attached.add(slot.dataset.aiSource);
      attach(slot);
    }
    const cards = [...threads.values()].filter(t => !attached.has(t.source.id));
    if (disc) {
      disc.hidden = !cards.length;
      disc.replaceChildren(h('summary', { class: 'dc-head' },
        review ? `AI review · Review #${review.id} · ${plural(findings.length, 'finding')}` : 'AI chat'),
      ...cards.filter(t => t.source.id.startsWith('general:')).reverse().map(t => card(t)),
      ...cards.filter(t => !t.source.id.startsWith('general:')).map(t => card(t)));
    }
    if (popup.matches(':popover-open')) {
      const t = threads.get(popup.firstChild.dataset.private);
      if (t) popup.replaceChildren(card(t, true));
      else hide();
    }
    const ready = [];
    let added = false;
    for (const { source, entries } of threads.values()) {
      for (const e of entries) if (e.key) {
        const status = rv.draft(e.key)?.disposition;
        if (!status) ready.push([source.id, e.turn.id]);
        if (status === 'Added') added = true;
      }
    }
    nextDraft.replaceChildren();
    if (ready.length) {
      nextDraft.append(h('span', null, ready.length + ' private draft' + (ready.length === 1 ? '' : 's')),
        button('Check drafts', () => openThread(ready[0][0], null, ready[0][1], true)));
    } else if (added && rv.openReview && (rv.data?.pending || rv.draft('review')?.text)) {
      nextDraft.append(button('Open review', rv.openReview));
    }
    redraw(true);
  }

  function annotations() {
    if (!writable()) return [];
    const result = [];
    for (const { source, entries } of threads.values()) {
      if (!source.target) continue;
      const draft = entries.find(e => e.key && !rv.draft(e.key)?.disposition);
      const label = notes.has(source.id) ? 'Queued' : draft ? 'Draft' : 'AI';
      if (label === 'AI' && source.id.startsWith('finding:')) continue;
      result.push({ target: source.target, label, title: label + ' · ' + source.label,
        open: anchor => openThread(source.id, anchor, draft?.turn.id, !!draft) });
    }
    return result;
  }

  function renderTray() {
    tray.replaceChildren();
    for (const [key, note] of notes) {
      tray.append(h('div', { class: 'agent-source' },
        button(note.label, () => openThread(key), { class: 'link', title: note.label }),
        button('×', () => keepQueued(key) || ask(note, '', 'remove'), { 'aria-label': 'Remove ' + note.label }),
        h('span', null, note.question)));
    }
  }

  update();
  return {
    bar: [toggle, begin, cancel, batch], rail, popups, hide, ask, destination, annotations,
    refreshComments, attach, keepQueued,
    question: (key) => notes.get(key)?.question,
    queued: (key) => notes.has(key),
    start(open) { if (open) setRail(true); poll(); },
    markers(path, line) {
      if (stale(review)) return [];
      return findings.flatMap((finding, i) => hasLine(finding) && finding.path === path && finding.line === line ? [button(String(i + 1), (event) => {
        event.stopPropagation();
        openThread(fid(i), event.currentTarget);
      }, { class: 'agent-mark', 'data-agent-mark': i, title: finding.title, 'aria-label': `Open AI finding ${i + 1}` })] : []);
    },
  };
}
