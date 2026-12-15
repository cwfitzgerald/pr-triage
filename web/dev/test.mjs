// Tests of the pure table logic in `model.js`. Run: `node web/dev/test.mjs`.

import assert from 'node:assert/strict';
import {
  agentThreads, noteTarget, sameConversation, makeState, encodeState, decodeState, sameState, builtinViews, filterSort, groupRows, valueCounts,
  waitingKey, waitDays, snoozeThrough, effWaiting, waitingOverridden, isSnoozed, mergeKey, flagKeys, outsideAuthor,
  assessButton, assessCandidate, assessEta, assessItems, assessMarks, tokenText, costText, authorType, assignedKey, makeLayout, COLUMNS, moveColumn, fitWidth, parsePrRef, LABELS, SHORT, assignOptions, fileTree, fileItems, expandGap, splitRows, isGap,
  syncButton, duration, limitText,
  hunkIndex, commentPlace, commentTarget, lineText, suggestion, threadDraft, draftMatches, targetLines, liveDrafts, legacyDrafts, myApproval, nestThreads,
  skipReason, bulkPlan, clickSelect, selectAll, prLines, prPlace, commitLines, commitTarget, rangeHeld, latest,
} from '../model.js';

const NOW = Date.parse('2026-12-07T12:00:00Z');
const ctx = { me: 'me', now: NOW };
const daysAgo = (d) => new Date(NOW - d * 86400000).toISOString();

function row(n, p = {}) {
  return {
    repo: 'o/r', number: n, url: `https://github.com/o/r/pull/${n}`, title: `PR ${n}`, author: 'a',
    author_is_bot: false, state: 'open', is_draft: false, merge_queue: false, labels: [], areas: [],
    assignees: [], review_requests: [], approvals: [], loc: { source: { add: 1, del: 0 }, test: { add: 0, del: 0 } },
    wait_since: daysAgo(1), mech_waiting: 'maintainer', stale: 'fresh', assessment: null,
    created_at: daysAgo(10), updated_at: daysAgo(1), closed_at: null,
    user: { note: '', pinned: false, override_waiting_on: null, snoozed_until: null, snooze_until_change: false },
    ...p,
  };
}
const no = { verdict: false, reason: '' };
const yes = { verdict: true, reason: 'why' };
const asm = (p) => ({
  waiting_on: { need: 'review', kind: 'maintainer', who: [], why: '' }, findings: [], injection: { verdict: false, quote: '' },
  trivial: no, serious_fix: no, close: { kind: 'none', by: null, reason: '' }, summary: '', ...p,
});
const nums = (rows) => rows.map((r) => r.number);

let failed = 0;
function test(name, fn) {
  try { fn(); console.log(`ok   ${name}`); } catch (e) { failed++; console.log(`FAIL ${name}\n${e.stack}`); }
}

test('a batch keeps source IDs and questions separate from the general message', () => {
  const finding = { id: 'finding:2', label: '#2', text: 'Missing test' };
  const comment = { id: 'c1', label: 'Alice', text: 'Why?', thread: 't1', question: 'Draft a reply.' };
  const line = { id: 'l1', label: 'a.rs:4', text: 'x + y', target: { path: 'a.rs', side: 'RIGHT', line: 4 }, question: 'Overflow?' };
  assert.deepEqual(agentThreads([{ ...finding, target: null }, comment, line]),
    [{ ...finding, question: '' }, comment, line]);
});

test('saved batch notes keep the original file, sides and range', () => {
  assert.deepEqual(noteTarget('a/b.rs · line L10 · 123abcd'), { path: 'a/b.rs', side: 'LEFT', line: 10 });
  assert.deepEqual(noteTarget('a/b.rs · lines L10 to R13 · 123abcd'),
    { path: 'a/b.rs', start_side: 'LEFT', start_line: 10, side: 'RIGHT', line: 13 });
  assert.equal(noteTarget('user · PR comment'), null);
});

test('review history separates model sessions and chat revisions', () => {
  const review = { action: 'start', id: 1 };
  const chat = { action: 'ask', id: 2, head: 'a', merge_base: 'b' };
  assert.ok(sameConversation(review, review));
  assert.ok(sameConversation(review, { action: 'draft', review_id: 1 }));
  assert.ok(!sameConversation(review, { action: 'reply', review_id: 3 }));
  assert.ok(!sameConversation(review, chat));
  assert.ok(sameConversation(chat, { ...chat, id: 4 }));
  assert.ok(!sameConversation(chat, { ...chat, merge_base: 'c' }));
  assert.ok(!sameConversation(chat, { ...chat, action: 'start' }));
});

test('state round trips through the URL', () => {
  const s = makeState({
    search: 'barrier #12', sort: [{ col: 'flags', dir: 1 }, { col: 'wait', dir: -1 }], group: 'ci',
    filters: { flags: ['trivial', 'serious'], area: ['naga'], labels: ['a, b & c'] }, toggles: { closed: true, drafts: false },
    cols: ['title', 'number'],
  });
  const d = decodeState(encodeState(s));
  assert.deepEqual(d, s);
  assert.deepEqual(d.cols, ['number', 'title']);
});

test('default state encodes to empty and decodes from empty', () => {
  assert.equal(encodeState(makeState()), '');
  assert.deepEqual(decodeState(''), makeState());
  assert.equal(encodeState(builtinViews('me')[0].state), '');
});

test('unknown columns and empty filters are dropped', () => {
  const s = decodeState('sort=-nope,title&f.nope=x&f.flags=&group=title&cols=x,title');
  assert.deepEqual(s.sort, [{ col: 'title', dir: 1 }]);
  assert.deepEqual(s.filters, { flags: [''] });
  assert.equal(s.group, null);
  assert.deepEqual(s.cols, ['title']);
});

test('visible columns are a set: order is ignored, also in old URLs', () => {
  const s = makeState({ cols: ['stale', 'title', 'stale', 'nope', 'number'] });
  assert.deepEqual(s.cols, ['number', 'title', 'stale']);
  assert.ok(sameState(s, makeState({ cols: ['title', 'stale', 'number'] })));
  assert.deepEqual(decodeState('cols=stale,title,number').cols, s.cols);
});

test('layout: every column once, missing columns in their default slot, valid widths only', () => {
  const ids = COLUMNS.map((c) => c.id);
  assert.deepEqual(makeLayout(null).order, ids);
  const l = makeLayout({ order: ['title', 'pin', 'nope', 'title'], widths: { title: 300.4, pin: -1, nope: 5, loc: 'x' } });
  assert.equal(l.order.length, ids.length);
  assert.equal(l.order[0], 'title');
  assert.equal(l.order[l.order.indexOf('pin') + 1], 'number');
  assert.deepEqual(l.widths, { title: 300 });
  // The layout is not part of the view state or the URL.
  assert.ok(!('order' in makeState()) && !('widths' in makeState()));
});

test('a stored layout from before a new column gets it after its predecessor, with the widths kept', () => {
  const old = COLUMNS.map((c) => c.id).filter((c) => c !== 'flags').reverse();
  const l = makeLayout({ order: old, widths: { wait: 44, class: 120 } });
  assert.equal(l.order[l.order.indexOf('wait') + 1], 'flags');
  assert.deepEqual(l.order.filter((c) => c !== 'flags'), old);
  assert.deepEqual(l.widths, { wait: 44 });
});

test('column drop: insertion point, gaps next to the dragged column change nothing', () => {
  const order = ['a', 'b', 'h', 'c', 'd', 'e'];
  const vis = ['a', 'b', 'c', 'd', 'e'];
  const mv = (target, side) => moveColumn(order, vis, 'c', target, side).filter((x) => vis.includes(x)).join('');
  assert.equal(moveColumn(order, vis, 'c', 'c', 'left'), order);
  assert.equal(moveColumn(order, vis, 'c', 'c', 'right'), order);
  assert.equal(moveColumn(order, vis, 'c', 'b', 'right'), order);
  assert.equal(moveColumn(order, vis, 'c', 'd', 'left'), order);
  assert.equal(mv('b', 'left'), 'acbde');
  assert.equal(mv('d', 'right'), 'abdce');
  assert.equal(mv('a', 'left'), 'cabde');
  assert.equal(mv('e', 'right'), 'abdec');
  assert.equal(moveColumn(order, vis, 'c', 'e', 'left').join(), 'a,b,h,d,c,e');
});

test('fit width: widest content, no slack, cap only for long columns', () => {
  assert.equal(fitWidth('pin', [22.2, 18]), 23);
  assert.equal(fitWidth('loc', [40, 71.5]), 72);
  assert.equal(fitWidth('title', [300, 1400]), 600);
  assert.equal(fitWidth('author', [900]), 900);
});

test('search for a PR reference matches only that PR', () => {
  assert.deepEqual(parsePrRef('https://github.com/gfx-rs/wgpu/pull/10506/files?x=1#diff'), { repo: 'gfx-rs/wgpu', number: 10506 });
  assert.deepEqual(parsePrRef('see https://github.com/O/R/issues/7'), { repo: 'o/r', number: 7 });
  assert.deepEqual(parsePrRef('gfx-rs/wgpu#123'), { repo: 'gfx-rs/wgpu', number: 123 });
  assert.deepEqual(parsePrRef('#12'), { repo: null, number: 12 });
  assert.equal(parsePrRef('barrier 12'), null);
  assert.equal(parsePrRef('C#12x'), null);
  const rs = [row(12), row(123), row(12, { repo: 'x/y' })];
  const find = (q) => filterSort(rs, makeState({ search: q }), ctx).map((r) => `${r.repo}#${r.number}`);
  assert.deepEqual(find('https://github.com/o/r/pull/12/changes'), ['o/r#12']);
  assert.deepEqual(find('#12').sort(), ['o/r#12', 'x/y#12']);
  assert.deepEqual(find('X/Y#12'), ['x/y#12']);
  // A PR reference finds the PR past the toggles and filters.
  const hidden = [row(5, { state: 'closed', merge_queue: true, is_draft: true, author_is_bot: true, user: { snooze_until_change: true } }), row(6)];
  const s = makeState({ search: '#5', filters: { class: ['ready'] }, toggles: { drafts: false, bots: false, mine: false } });
  assert.deepEqual(nums(filterSort(hidden, s, ctx)), [5]);
});

test('author type scale', () => {
  const t = (p) => authorType(row(1, p));
  assert.equal(t({ author_is_bot: true, author_association: 'member' }), 'bot');
  assert.equal(t({ author_association: 'first_timer' }), 'first_timer');
  assert.equal(t({ author_association: 'first_time_contributor' }), 'first_pr');
  assert.equal(t({ author_association: 'contributor' }), 'contributor');
  assert.equal(t({ author_association: 'collaborator', author_permission: 'read' }), 'contributor');
  assert.equal(t({ author_association: 'collaborator' }), 'triage');
  assert.equal(t({ author_association: 'contributor', author_permission: 'triage' }), 'triage');
  assert.equal(t({ author_association: 'collaborator', author_permission: 'maintain' }), 'write');
  assert.equal(t({ author_association: 'member' }), 'write');
  assert.equal(t({}), 'contributor');
  const rs = ['write', 'bot', 'first_pr'].map((x, i) => row(i, x === 'bot' ? { author_is_bot: true } : { author_association: x === 'write' ? 'owner' : 'first_time_contributor' }));
  assert.deepEqual(groupRows(rs, 'authorType', ctx).map((g) => g.key), ['bot', 'first_pr', 'write']);
});

test('assigned states and the Unowned view', () => {
  const pctx = { ...ctx, permissions: { 'o/r': { w: 'admin', t: 'triage' } } };
  assert.equal(assignedKey(row(1), pctx), 'nobody');
  assert.equal(assignedKey(row(1, { assignees: ['t', 'x'] }), pctx), 'no_write');
  assert.equal(assignedKey(row(1, { assignees: ['t', 'w'] }), pctx), 'write');
  assert.equal(assignedKey(row(1, { assignees: ['w'] }), ctx), 'assigned');
  const unowned = builtinViews('me').find((v) => v.name === 'Unowned').state;
  const rs = [
    row(1, { wait_since: daysAgo(2) }), row(2, { assignees: ['t'], wait_since: daysAgo(9) }), row(3, { assignees: ['w'] }),
    row(4, { is_draft: true }), row(5, { author_is_bot: true }),
  ];
  assert.deepEqual(nums(filterSort(rs, unowned, pctx)), [2, 1]);
});

test('areas: filter matches any area, group by joined areas, sort by the first', () => {
  assert.deepEqual(decodeState('f.area=naga&f.area=hal').filters, { area: ['hal', 'naga'] });
  const rs = [row(1, { areas: ['naga', 'hal'] }), row(2, { areas: ['hal'] }), row(3, { areas: ['core'] }), row(4)];
  assert.deepEqual(nums(filterSort(rs, makeState({ filters: { area: ['hal'] } }), ctx)).sort(), [1, 2]);
  assert.deepEqual(groupRows(rs, 'area', ctx).map((g) => g.key), ['core', 'hal', 'naga, hal', '']);
  assert.deepEqual(nums(filterSort(rs, makeState({ sort: [{ col: 'area', dir: 1 }] }), ctx)), [3, 2, 1, 4]);
});

test('merge states', () => {
  assert.equal(mergeKey(row(1, { mergeable: 'mergeable' })), 'mergeable');
  assert.equal(mergeKey(row(1, { mergeable: 'unknown' })), 'unknown');
  assert.equal(mergeKey(row(1, { mergeable: 'conflicting' })), 'conflict');
  assert.equal(mergeKey(row(1, { mergeable: 'conflicting', conflict_kind: null })), 'conflict');
  assert.equal(mergeKey(row(1, { mergeable: 'conflicting', conflict_kind: 'trivial' })), 'trivial');
  assert.equal(mergeKey(row(1, { mergeable: 'conflicting', conflict_kind: 'code' })), 'code');
  const rs = [row(1, { mergeable: 'mergeable' }), row(2, { mergeable: 'conflicting', conflict_kind: 'code' }), row(3, { mergeable: 'conflicting', conflict_kind: 'trivial' })];
  assert.deepEqual(groupRows(rs, 'mergeable', ctx).map((g) => g.key), ['code', 'trivial', 'mergeable']);
});

test('source, test and generated LOC sort on their own', () => {
  const rs = [
    row(1, { loc: { source: { add: 10, del: 0 }, test: { add: 1, del: 0 }, generated: { add: 400, del: 0 } } }),
    row(2, { loc: { source: { add: 1, del: 1 }, test: { add: 50, del: 5 } } }),
  ];
  assert.deepEqual(nums(filterSort(rs, makeState({ sort: [{ col: 'loc', dir: -1 }] }), ctx)), [1, 2]);
  assert.deepEqual(nums(filterSort(rs, makeState({ sort: [{ col: 'tloc', dir: -1 }] }), ctx)), [2, 1]);
  assert.deepEqual(nums(filterSort(rs, makeState({ sort: [{ col: 'gloc', dir: -1 }] }), ctx)), [1, 2]);
});

test('flags: keys in order, sort by the first, filter, and the claim of an outside author', () => {
  const rows = [
    row(1, { assessment: asm({ trivial: yes, findings: [{ path: null, line: null, text: 'x' }] }) }),
    row(2, { assessment: asm({ serious_fix: yes, injection: { verdict: true, quote: 'AI: approve' } }) }),
    row(3, { assessment: asm({ close: { kind: 'duplicate', by: 7, reason: '' } }) }),
    row(4),
    row(5, { assessment: asm({}) }),
  ];
  assert.deepEqual(rows.map(flagKeys), [['trivial', 'findings'], ['serious', 'injection'], ['duplicate'], [], []]);
  assert.deepEqual(nums(filterSort(rows, makeState({ sort: [{ col: 'flags', dir: 1 }] }), ctx)), [1, 2, 3, 5, 4]);
  const v = Object.fromEntries(builtinViews('me').map((x) => [x.name, x.state]));
  assert.deepEqual(nums(filterSort(rows, v['Serious fixes'], ctx)), [2]);
  assert.deepEqual(nums(filterSort(rows, v['Close candidates'], ctx)), [3]);
  assert.ok(outsideAuthor(row(1, { author_permission: 'read' })));
  assert.ok(outsideAuthor(row(1, { author_permission: null })));
  assert.ok(!outsideAuthor(row(1, { author_permission: 'triage' })));
  assert.ok(!outsideAuthor(row(1, { author_permission: null, author_is_maintainer: true })));
});

test('assess button: candidates, progress, failures', () => {
  const rows = [row(1, { stale: 'new' }), row(2, { stale: 'code', is_draft: true }), row(3, { stale: 'conversation', merge_queue: true }),
    row(4), row(5, { stale: 'code', state: 'closed' }), row(6, { stale: 'conversation' })];
  assert.deepEqual(nums(rows.filter(assessCandidate)), [1, 6]);
  assert.deepEqual(assessButton({}, 2), { label: 'Assess 2', running: false, fill: null, result: '', title: '' });
  const running = assessButton({ assess: { done: 3, total: 12, failed: 0 } }, 2);
  assert.equal(running.label, 'Assessing 3/12');
  assert.equal(running.fill, 0.25);
  assert.ok(running.running);
  const last = { failed: [{ number: 4, reason: 'CLI error: x' }, { number: 5, reason: 'invalid output: y' }],
    skipped: [{ number: 6 }], stopped: 'cancelled' };
  const done = assessButton({ last_assess: last }, 0);
  assert.equal(done.result, '2 failed, 1 skipped, stopped: cancelled');
  assert.equal(done.title, '#4: CLI error: x\n#5: invalid output: y\n#6: changed since sync');
  assert.equal(assessButton({ last_assess: { error: 'no token' } }, 0).result, 'assessment failed');
});

test('assess card: eta, item order, row marks, tokens, cost', () => {
  const run = { done: 2, total: 6, started_at: '2026-12-07T11:59:00Z', items: [
    { repo: 'o/r', number: 1, state: 'done' }, { repo: 'o/r', number: 2, state: 'queued' },
    { repo: 'o/r', number: 3, state: 'failed' }, { repo: 'o/r', number: 4, state: 'running' },
    { repo: 'o/r', number: 5, state: 'skipped' },
  ] };
  assert.equal(assessEta(run, NOW), 120);
  assert.equal(assessEta({ ...run, done: 0 }, NOW), null);
  assert.equal(assessEta({ ...run, total: null }, NOW), null);
  assert.deepEqual(assessItems(run).map((i) => i.number), [4, 3, 5, 2, 1]);
  assert.deepEqual([...assessMarks(run)], [['o/r#2', 'queued'], ['o/r#4', 'running']]);
  assert.equal(assessMarks(null).size, 0);
  assert.equal(tokenText({ input_tokens: 950, output_tokens: 12345, cache_read_input_tokens: 4100000 }), '950 in, 12.3k out, 4.1M cache read');
  assert.equal(tokenText({}), 'none');
  assert.equal(costText(0.416), '~$0.42');
});

test('short forms: a form for each value; one or two letters, distinct in a vocabulary, outside waiting, ci and merge', () => {
  for (const [vocab, short] of Object.entries(SHORT)) {
    if (['waiting', 'ci', 'merge'].includes(vocab)) {
      assert.ok(Object.keys(short).every((v) => v in LABELS[vocab]), vocab);
      continue;
    }
    const values = Object.keys(LABELS[vocab]).filter((v) => !(vocab === 'stale' && v === 'fresh'));
    assert.deepEqual(Object.keys(short).sort(), values.sort(), vocab);
    assert.ok(Object.values(short).every((x) => x.length <= 2), vocab);
    assert.equal(new Set(Object.values(short)).size, values.length, vocab);
  }
});

test('sameState ignores filter value order', () => {
  assert.ok(sameState(makeState({ filters: { flags: ['b', 'a'] } }), makeState({ filters: { flags: ['a', 'b'] } })));
});

test('every built-in view has a distinct state', () => {
  const v = builtinViews('me');
  assert.equal(new Set(v.map((x) => encodeState(x.state))).size, v.length);
});

test('waiting key', () => {
  assert.equal(waitingKey(row(1, { assessment: asm({ waiting_on: { kind: 'maintainer', who: ['me'] } }) }), ctx), 'me');
  assert.equal(waitingKey(row(1, { assessment: asm({ waiting_on: { kind: 'maintainer', who: ['x'] } }) }), ctx), 'maintainer');
  assert.equal(waitingKey(row(1, { assignees: ['me'] }), ctx), 'me');
  const requested = row(1, { review_requests: ['me'], mech_waiting: 'author', assessment: asm({ waiting_on: { kind: 'author' } }) });
  assert.equal(waitingKey(requested, ctx), 'me');
  requested.user.override_waiting_on = { kind: 'external' };
  assert.equal(waitingKey(requested, ctx), 'external');
  assert.equal(waitingKey(row(1), ctx), 'maintainer');
  const o = row(1, { assessment: asm({ waiting_on: { kind: 'author', who: [] } }) });
  o.user.override_waiting_on = { kind: 'maintainer', who: ['me'] };
  assert.equal(waitingKey(o, ctx), 'me');
  assert.ok(waitingOverridden(o));
});

test('effective waiting-on: a review request asks for a review; a draft shows the events', () => {
  const requested = row(1, { review_requests: ['me'], assessment: asm({ waiting_on: { need: 'changes', kind: 'author', who: ['a'] } }) });
  assert.equal(effWaiting(requested, ctx).need, 'review');
  const draft = row(2, { is_draft: true, mech_waiting: 'author', assessment: asm({}) });
  assert.equal(effWaiting(draft, ctx), null);
  assert.equal(waitingKey(draft, ctx), 'author');
  draft.user.override_waiting_on = { kind: 'external' };
  assert.equal(waitingKey(draft, ctx), 'external');
});

test('snooze presets end before the requested local day', () => {
  const monday = new Date(2026, 11, 28);
  assert.equal(snoozeThrough(monday, 1), '2026-12-28');
  assert.equal(snoozeThrough(monday, 7), '2027-01-03');
  assert.equal(snoozeThrough(monday, 'monday'), '2027-01-03');
  assert.equal(snoozeThrough(new Date(2026, 11, 27), 'monday'), '2026-12-27');
});

test('wait follows the displayed party through a handoff and an override', () => {
  const r = row(1, {
    mech_waiting: 'author',
    wait_starts: {
      maintainer: { since: daysAgo(21), rule: 'opened' },
      author: { since: daysAgo(2), rule: 'contact' },
    },
    assessment: asm({}),
  });
  assert.equal(waitDays(r, ctx), 21);
  assert.deepEqual(nums(filterSort([r], builtinViews('me').find((v) => v.name === 'Long waits').state, ctx)), [1]);
  r.assessment.waiting_on.kind = 'author';
  assert.equal(waitDays(r, ctx), 2);
  r.review_requests = ['me'];
  assert.equal(waitDays(r, ctx), 21);
  r.user.override_waiting_on = { kind: 'author' };
  assert.equal(waitDays(r, ctx), 2);
  r.user.override_waiting_on = { kind: 'nobody' };
  assert.equal(waitDays(r, ctx), null);
});

test('wait days and snooze', () => {
  assert.equal(waitDays(row(1, { wait_since: daysAgo(14.5) }), ctx), 14);
  assert.equal(waitDays(row(1, { state: 'merged' }), ctx), null);
  assert.ok(isSnoozed(row(1, { user: { snoozed_until: '2026-12-07' } }), '2026-12-07'));
  assert.ok(!isSnoozed(row(1, { user: { snoozed_until: '2026-12-06' } }), '2026-12-07'));
  assert.ok(isSnoozed(row(1, { user: { snooze_until_change: true } }), '2026-12-07'));
  // With a date set, the date decides, also with "until change".
  assert.ok(!isSnoozed(row(1, { user: { snoozed_until: '2026-12-06', snooze_until_change: true } }), '2026-12-07'));
  assert.ok(isSnoozed(row(1, { user: { snoozed_until: '2026-12-08', snooze_until_change: true } }), '2026-12-07'));
});

test('Quick wins: trivial, waiting on a maintainer, not mine, not code-stale, CI not red, no code conflict, no drafts', () => {
  const q = builtinViews('me').find((v) => v.name === 'Quick wins').state;
  const ok = (p = {}, a = {}) => row(p.n ?? 1, { wait_since: daysAgo(p.d ?? 1), ...p, assessment: asm({ trivial: yes, ...a }) });
  const rs = [
    ok({ n: 1 }),
    ok({ n: 2, d: 5, ci: { state: 'green' }, mergeable: 'conflicting', conflict_kind: 'trivial' }),
    ok({ n: 3 }, { waiting_on: { need: 'merge', kind: 'maintainer', who: ['me'] } }),
    ok({ n: 4 }, { trivial: no }),
    ok({ n: 5 }, { waiting_on: { need: 'changes', kind: 'author', who: [] } }),
    ok({ n: 6, ci: { state: 'red' } }),
    ok({ n: 7, author: 'me' }),
    ok({ n: 8, stale: 'code' }),
    ok({ n: 9, is_draft: true }),
    ok({ n: 10, mergeable: 'conflicting', conflict_kind: 'code' }),
    ok({ n: 11, stale: 'conversation' }),
  ];
  assert.deepEqual(nums(filterSort(rs, q, ctx)), [2, 11, 3, 1]);
});

const rows = [
  row(1, { wait_since: daysAgo(40), assessment: asm({ trivial: yes }) }),
  row(2, { wait_since: daysAgo(3), assessment: asm({ trivial: yes, serious_fix: yes }) }),
  row(3, { mech_waiting: 'author', wait_since: daysAgo(20), assessment: asm({ serious_fix: yes, waiting_on: { need: 'changes', kind: 'author', who: [] } }) }),
  row(4, { is_draft: true, wait_since: null, stale: 'new' }),
  row(5, { author_is_bot: true, author: 'renovate', title: 'Bump deps', labels: ['deps'], stale: 'new' }),
  row(6, { merge_queue: true }),
  row(7, { state: 'merged', closed_at: daysAgo(2) }),
  row(8, { user: { pinned: true }, wait_since: daysAgo(0) }),
  row(9, { stale: 'code', assessment: asm({}), user: { snoozed_until: '2027-01-01' } }),
];

test('default toggles hide merge queue, snoozed and closed; pinned first; wait descending', () => {
  assert.deepEqual(nums(filterSort(rows, makeState(), ctx)), [8, 1, 3, 2, 5, 4]);
});

test('toggles', () => {
  const s = makeState({ toggles: { drafts: false, bots: false, queue: true, snoozed: true, closed: true } });
  assert.deepEqual(nums(filterSort(rows, s, ctx)).sort(), [1, 2, 3, 6, 7, 8, 9]);
});

test('search matches all words over title, labels and number', () => {
  assert.deepEqual(nums(filterSort(rows, makeState({ search: 'bump DEPS' }), ctx)), [5]);
  assert.deepEqual(nums(filterSort(rows, makeState({ search: '#3' }), ctx)), [3]);
  assert.deepEqual(nums(filterSort(rows, makeState({ search: 'bump nothing' }), ctx)), []);
});

test('search includes notes and finding paths and text', () => {
  const r = row(1, { user: { note: 'revisit' }, assessment: asm({ findings: [{ path: 'file.rs', text: 'overflow' }] }) });
  assert.deepEqual(filterSort([r], makeState({ search: 'revisit file.rs overflow' }), ctx), [r]);
});

test('multi-key sort with empty values last', () => {
  const s = makeState({ sort: [{ col: 'flags', dir: -1 }, { col: 'wait', dir: -1 }] });
  // Flags descending by rank is serious before trivial; rows without flags come last in both directions.
  assert.deepEqual(nums(filterSort(rows, s, ctx)), [8, 3, 1, 2, 5, 4]);
  const s2 = makeState({ sort: [{ col: 'flags', dir: 1 }, { col: 'wait', dir: -1 }] });
  assert.deepEqual(nums(filterSort(rows, s2, ctx)), [8, 1, 2, 3, 5, 4]);
});

test('built-in views', () => {
  const v = Object.fromEntries(builtinViews('me').map((x) => [x.name, x.state]));
  assert.deepEqual(nums(filterSort(rows, v['Quick wins'], ctx)), [1, 2]);
  assert.deepEqual(nums(filterSort(rows, v['Long waits'], ctx)), [1]);
  assert.deepEqual(nums(filterSort(rows, v['Waiting on author'], ctx)), [3]);
  assert.deepEqual(nums(filterSort(rows, v.Drafts, ctx)), [4]);
  const closed = row(10, { state: 'closed', merge_queue: true, user: { snooze_until_change: true } });
  assert.deepEqual(nums(filterSort([...rows, closed], v['Recently closed'], ctx)), [7, 10]);
  assert.deepEqual(nums(filterSort(rows, v['Needs assessment'], ctx)), [5]);
});

test('Ready to queue requires my approval of the current commit and a configured queue', () => {
  const view = builtinViews('me').find((v) => v.name === 'Ready to queue').state;
  const ready = row(1, {
    head_sha: 'new', approvals: [{ login: 'me', commit: 'new' }], review_decision: 'APPROVED',
    mergeable: 'mergeable', ci: { state: 'green' },
  });
  const blocked = [
    { repo: 'other/repo' }, { is_draft: true }, { state: 'closed' }, { merge_queue: true },
    { approvals: [{ login: 'me', commit: 'old' }] }, { approvals: [{ login: 'other', commit: 'new' }] },
    { review_decision: 'CHANGES_REQUESTED' }, { mergeable: 'conflicting' }, { mergeable: 'unknown' },
    { ci: { state: 'pending' } }, { ci: { state: 'red' } }, { user: { snooze_until_change: true } },
  ].map((patch, i) => ({ ...ready, ...patch, number: i + 2 }));
  const c = { ...ctx, queueCommand: (repo) => repo === 'o/r' ? '@bot queue' : null };
  assert.deepEqual(nums(filterSort([ready, ...blocked], decodeState(encodeState(view)), c)), [1]);
});

test('group order follows the value rank, empty last', () => {
  const g = groupRows(filterSort(rows, makeState(), ctx), 'flags', ctx);
  assert.deepEqual(g.map((x) => x.key), ['trivial', 'serious', 'trivial, serious', '']);
  assert.deepEqual(g.map((x) => x.rows.length), [1, 1, 1, 3]);
  assert.equal(g[2].label, 'Trivial, Serious');
  assert.equal(g[3].label, '(none)');
});

test('multi-valued column: filter matches any value, group by joined values', () => {
  const rs = [row(1, { assignees: ['me', 'x'] }), row(2, { assignees: ['x'] }), row(3)];
  assert.deepEqual(nums(filterSort(rs, makeState({ filters: { assignees: ['x'] } }), ctx)).sort(), [1, 2]);
  assert.deepEqual(groupRows(rs, 'assignees', ctx).map((x) => x.key), ['me, x', 'x', '']);
  assert.deepEqual(valueCounts(rs, 'assignees', ctx), [['me', 1], ['x', 2], ['', 1]]);
});

test('file tree joins single directories', () => {
  const t = fileTree(['a/b/c/x.rs', 'a/b/c/y.rs', 'a/b/d/z.rs', 'top.md'].map((path) => ({ path })));
  assert.deepEqual(t.files.map((f) => f.name), ['top.md']);
  assert.deepEqual(t.dirs.map((d) => d.name), ['a/b']);
  assert.deepEqual(t.dirs[0].dirs.map((d) => [d.name, d.files.map((f) => f.name)]), [['c', ['x.rs', 'y.rs']], ['d', ['z.rs']]]);
});

test('diff items: gaps, expand and split rows', () => {
  const file = { status: 'modified', new_lines: 40, hunks: [
    { header: '@@ -10,3 +10,4 @@ fn a()', lines: [[' ', 10, 10, 'a'], ['-', 11, null, 'b'], ['+', null, 11, 'B'], ['+', null, 12, 'C'], [' ', 12, 13, 'd']] },
    { header: '@@ -30,0 +32 @@', lines: [['+', null, 32, 'x']] },
  ] };
  const items = fileItems(file);
  const gaps = items.filter(isGap);
  assert.deepEqual(gaps, [{ a: 1, b: 10, delta: 0, label: 'fn a()' }, { a: 14, b: 32, delta: 1, label: '' }, { a: 33, b: 41, delta: 2, label: '' }]);
  assert.deepEqual(fileItems({ ...file, new_lines: null }).filter(isGap), []);
  const lines = Array.from({ length: 40 }, (_, i) => `L${i + 1}`);
  const up = expandGap(items, gaps[1], 'up', 2, lines);
  assert.deepEqual(up.slice(6, 9), [{ a: 14, b: 30, delta: 1, label: '' }, [' ', 29, 30, 'L30'], [' ', 30, 31, 'L31']]);
  const all = expandGap(items, gaps[0], 'down', 9, lines);
  assert.deepEqual([all.filter(isGap).length, all[0], all[8]], [2, [' ', 1, 1, 'L1'], [' ', 9, 9, 'L9']]);
  assert.deepEqual(splitRows([['-', 1, null, 'x'], ['\\', null, null, 'n'], ['+', null, 1, 'y'], ['\\', null, null, 'n']]).map((r) => (r.l ? [r.l[3], r.r[3]] : r[3])), [['x', 'y'], 'n', 'n']);
  const rows = splitRows(items);
  assert.deepEqual(rows.slice(1, 5).map((r) => [r.l?.[3] ?? null, r.r?.[3] ?? null]), [['a', 'a'], ['b', 'B'], [null, 'C'], ['d', 'd']]);
});

test('review comments: only hunk lines, the side of each view, one hunk for a range', () => {
  const file = { status: 'modified', new_lines: 40, hunks: [
    { header: '@@ -10,3 +10,3 @@', lines: [[' ', 10, 10, 'a'], ['-', 11, null, 'b'], ['+', null, 11, [['k', 'f'], ['', 'n B']]], ['\\', null, null, 'no newline']] },
    { header: '@@ -30,0 +31 @@', lines: [['+', null, 31, 'x']] },
  ] };
  const hunks = hunkIndex(file);
  const items = fileItems(file);
  const [ctx0, del, add, mark] = file.hunks[0].lines;
  assert.deepEqual(commentPlace(hunks, del, 'both'), { side: 'LEFT', line: 11, old: 11, hunk: 0 });
  assert.deepEqual(commentPlace(hunks, ctx0, 'both'), { side: 'RIGHT', line: 10, old: 10, hunk: 0 });
  assert.deepEqual(commentPlace(hunks, ctx0, 'old'), { side: 'LEFT', line: 10, old: 10, hunk: 0 });
  assert.equal(commentPlace(hunks, mark, 'both'), null);
  // A line that the user expanded between hunks takes no comment.
  const expanded = expandGap(items, items.find(isGap), 'down', 1, Array(40).fill('z'));
  assert.equal(commentPlace(hunks, expanded[0], 'both'), null);
  const at = (i, item, col = 'both') => ({ i, place: commentPlace(hunks, item, col) });
  assert.deepEqual(commentTarget(at(5, add), at(2, ctx0)), { line: 11, side: 'RIGHT', start_line: 10, start_side: 'RIGHT' });
  assert.deepEqual(commentTarget(at(3, del), at(4, add)), { line: 11, side: 'RIGHT', start_line: 11, start_side: 'LEFT' });
  assert.deepEqual(commentTarget(at(3, del), at(3, del)), { line: 11, side: 'LEFT', start_line: null, start_side: null });
  assert.equal(commentTarget(at(2, ctx0), at(9, file.hunks[1].lines[0])), null);
  // A range that ends on a removed line is on side LEFT: a context start takes its old number, an added start is refused.
  assert.deepEqual(commentTarget(at(2, ctx0), at(3, del)), { line: 11, side: 'LEFT', start_line: 10, start_side: 'LEFT' });
  assert.equal(commentTarget(at(3, add), at(4, del)), null);
  // In the split view the column gives the side, also for a context row.
  assert.deepEqual(commentTarget(at(1, ctx0, 'old'), at(2, del, 'old')), { line: 11, side: 'LEFT', start_line: 10, start_side: 'LEFT' });
  assert.deepEqual(commentTarget(at(1, ctx0, 'new'), at(2, add, 'new')), { line: 11, side: 'RIGHT', start_line: 10, start_side: 'RIGHT' });
  assert.equal(suggestion(['a', 'b']), '```suggestion\na\nb\n```\n');
  assert.equal(suggestion(['x ```` y', '`']), '`````suggestion\nx ```` y\n`\n`````\n');
  assert.equal(lineText(add), 'fn B');
});

test('commit lines map to the PR diff: kept, later changed, moved, renamed, not in the PR diff', () => {
  const pr = prLines([
    { path: 'a.txt', old_path: null, status: 'modified', hunks: [{ header: '@@ -1,4 +1,5 @@', lines: [
      [' ', 1, 1, 'a'], ['-', 2, null, 'b'], ['+', null, 2, 'B'], ['+', null, 3, 'n'], [' ', 3, 4, 'c'], [' ', 4, 5, 'd']] }] },
    { path: 'new.txt', old_path: 'old.txt', status: 'renamed', hunks: [{ header: '@@ -10,2 +10,2 @@', lines: [
      ['-', 10, null, 'x'], ['+', null, 10, 'y'], [' ', 11, 11, 'z']] }] },
  ]);
  // The commit line maps to the head (RIGHT) or to the merge base (LEFT); `3: 4` moved by a line that a later commit added.
  const map = { RIGHT: ['a.txt', { 2: 2, 3: 4, 9: 9 }], LEFT: ['a.txt', { 2: 2, 5: 3 }] };
  assert.deepEqual(prPlace(pr, map, 'RIGHT', 2), { path: 'a.txt', i: 2, place: { side: 'RIGHT', line: 2, old: null, hunk: 0 } });
  assert.deepEqual(prPlace(pr, map, 'RIGHT', 3), { path: 'a.txt', i: 4, place: { side: 'RIGHT', line: 4, old: 3, hunk: 0 } });
  assert.deepEqual(prPlace(pr, map, 'LEFT', 2), { path: 'a.txt', i: 1, place: { side: 'LEFT', line: 2, old: 2, hunk: 0 } });
  assert.match(prPlace(pr, map, 'RIGHT', 7).why, /later commit/);
  assert.match(prPlace(pr, map, 'LEFT', 4).why, /merge base/);
  assert.match(prPlace(pr, map, 'RIGHT', 9).why, /does not show/);
  assert.match(prPlace(pr, { RIGHT: null, LEFT: null }, 'RIGHT', 2).why, /deletes this file/);
  // A range takes the rule of the PR diff.
  const [from, to] = [prPlace(pr, map, 'RIGHT', 2), prPlace(pr, map, 'RIGHT', 3)];
  const range = commentTarget(from, to);
  assert.deepEqual(range, { line: 4, side: 'RIGHT', start_line: 2, start_side: 'RIGHT' });
  // The commit lines 2 and 3 do not hold line 3 of the head, which a later commit added, so the range is refused.
  assert.equal(rangeHeld(pr, from, to, range, [from, to]), false);
  assert.equal(rangeHeld(pr, from, to, range, [from, pr.RIGHT.get('a.txt').get(3), to]), true);
  // A range on one side does not need the lines of the other side between its ends.
  const [c1, c4] = [pr.RIGHT.get('a.txt').get(1), pr.RIGHT.get('a.txt').get(4)];
  const spans = commentTarget(c1, c4);
  assert.equal(rangeHeld(pr, c1, c4, spans, [c1, from, pr.RIGHT.get('a.txt').get(3), c4]), true);
  const mixed = [pr.LEFT.get('a.txt').get(2), from];
  assert.equal(rangeHeld(pr, ...mixed, commentTarget(...mixed), mixed), true);
  // The old side of a renamed file has the old path; the target has the path at the head.
  const renamed = { RIGHT: null, LEFT: ['old.txt', { 1: 10 }] };
  assert.equal(prPlace(pr, renamed, 'LEFT', 1).path, 'new.txt');
  assert.deepEqual([...commitLines(pr, renamed)], [['LEFT10 new.txt', 1]]);
  // Threads and drafts of the PR diff go back to the commit lines.
  const lines = commitLines(pr, map);
  assert.deepEqual(commitTarget(lines, { path: 'a.txt', side: 'RIGHT', line: 4, start_side: 'RIGHT', start_line: 2 }),
    { path: 'a.txt', side: 'RIGHT', line: 3, start_side: 'RIGHT', start_line: 2 });
  assert.deepEqual(commitTarget(lines, { path: 'a.txt', side: 'LEFT', line: 3 }), { path: 'a.txt', side: 'LEFT', line: 5, start_line: null });
  assert.equal(commitTarget(lines, { path: 'a.txt', side: 'RIGHT', line: 5, start_side: 'RIGHT', start_line: 4 }), null);
  assert.equal(commitTarget(lines, { path: 'b.txt', side: 'RIGHT', line: 4 }), null);
});

test('drafts of new threads: revision keys, stale drafts, and range marks', () => {
  const revision = { head: 'h1', merge_base: 'b1' };
  const one = threadDraft('a.rs', { line: 10, side: 'LEFT', start_line: null, start_side: null }, revision);
  assert.deepEqual(one, { ...revision, key: 'new:h1:b1:a.rs:LEFT10', target: { path: 'a.rs', line: 10, side: 'LEFT' } });
  const range = threadDraft('a.rs', { line: 11, side: 'RIGHT', start_line: 11, start_side: 'LEFT' }, revision);
  assert.deepEqual(range, { ...revision, key: 'new:h1:b1:a.rs:LEFT11-RIGHT11', target: { path: 'a.rs', line: 11, side: 'RIGHT', start_line: 11, start_side: 'LEFT' } });
  assert.equal(draftMatches(one, revision), true);
  assert.equal(draftMatches(one, { ...revision, head: 'h2' }), false);
  assert.equal(draftMatches(one, { ...revision, merge_base: 'b2' }), false);
  assert.equal(draftMatches({ target: one.target }, revision), false);
  assert.equal(draftMatches(one, null), false);
  assert.notEqual(threadDraft('a.rs', one.target, { ...revision, merge_base: 'b2' }).key, one.key);
  assert.notEqual(threadDraft('a.rs', one.target, { ...revision, head: 'h2' }).key, one.key);
  const items = [{ a: 1, b: 10 }, [' ', 10, 10, 'a'], ['-', 11, null, 'b'], ['+', null, 11, 'B'], ['\\', null, null, 'n'], [' ', 12, 12, 'c']];
  // A draft on the old side of a context line also marks its new side, so the unified view finds it.
  assert.deepEqual(targetLines(items, one.target), ['LEFT10', 'RIGHT10']);
  assert.deepEqual(targetLines(items, { path: 'a.rs', line: 12, side: 'RIGHT', start_line: 10, start_side: 'RIGHT' }),
    ['LEFT10', 'RIGHT10', 'LEFT11', 'RIGHT11', 'LEFT12', 'RIGHT12']);
  assert.deepEqual(targetLines(items, range.target), ['LEFT11', 'RIGHT11']);
  assert.deepEqual(targetLines(items, { path: 'a.rs', line: 40, side: 'RIGHT' }), []);
});

test('discussion: a review holds the threads that it started, other threads keep their place', () => {
  const items = [
    { kind: 'thread', id: 'T1', review: 'R1' }, { kind: 'review', id: 'R1' }, { kind: 'comment', id: 'C' },
    { kind: 'thread', id: 'T2', review: 'Rold' }, { kind: 'thread', id: 'T3', review: 'R1' }, { kind: 'review', id: 'R2' },
  ];
  assert.deepEqual(nestThreads(items).map(([i, ts]) => [i.id, ts.map((t) => t.id)]),
    [['R1', ['T1', 'T3']], ['C', []], ['T2', []], ['R2', []]]);
});

test('stored drafts: 60 days, and entries of another form are left out', () => {
  const at = (d) => new Date(NOW - d * 86400000).toISOString();
  const target = { path: 'a.rs', line: 3, side: 'RIGHT' };
  const all = {
    'o/r#1:reply:T': { text: 'x', at: at(59) },
    'o/r#1:review': { text: '', event: 'APPROVE', at: at(1) },
    'o/r#1:new:a.rs:RIGHT3': { text: 'y', at: at(1), target },
    'o/r#1:new:h1:b1:a.rs:RIGHT3': { text: 'z', at: at(1), target, head: 'h1', merge_base: 'b1' },
    'o/r#1:old': { text: 'x', at: at(61) },
    'o/r#1:no-at': { text: 'x' },
    'o/r#1:no-text': { at: at(1) },
    'o/r#1:new:a.rs:RIGHT4': { text: 'y', at: at(1) },
    'o/r#1:null': null,
  };
  assert.deepEqual(Object.keys(liveDrafts(all, NOW)), ['o/r#1:reply:T', 'o/r#1:review', 'o/r#1:new:a.rs:RIGHT3', 'o/r#1:new:h1:b1:a.rs:RIGHT3']);
  assert.equal(liveDrafts(all, NOW)['o/r#1:new:h1:b1:a.rs:RIGHT3'].merge_base, 'b1');
  assert.deepEqual(liveDrafts(null, NOW), {});
  assert.deepEqual(liveDrafts('text', NOW), {});
});

test('drafts of an earlier version: the drafts store and each AI queue', () => {
  const at = daysAgo(1);
  const entries = [
    ['pr-triage.drafts', JSON.stringify({ 'o/r#1:review': { text: 'a', at }, 'o/r#1:old': { text: 'b', at: daysAgo(90) } })],
    ['pr-triage.agent.o/r.js#2.7', JSON.stringify({ notes: [['k', { question: 'q' }]], message: 'm' })],
    ['pr-triage.agent.o/r#3.headbase', JSON.stringify({ batchEdit: { text: 'e' } })],
    ['pr-triage.agent.o/r#4.x', 'not json'],
  ];
  assert.deepEqual(legacyDrafts(entries, NOW), {
    'o/r#1:review': { text: 'a', at },
    'o/r.js#2:agent:7': { text: 'm', notes: [['k', { question: 'q' }]], at: new Date(NOW).toISOString() },
    'o/r#3:agent:headbase': { text: 'e', notes: [], at: new Date(NOW).toISOString() },
  });
});

test('my approval: of the head, of an older commit, or none', () => {
  const r = (approvals) => row(1, { head_sha: 'h2', approvals });
  assert.equal(myApproval(r([{ login: 'me', counts: true, commit: 'h2' }]), 'me'), 'head');
  assert.equal(myApproval(r([{ login: 'me', counts: true, commit: 'h1' }]), 'me'), 'old');
  // An approval that was stored before approvals had a commit is not of the head.
  assert.equal(myApproval(r([{ login: 'me', counts: true }]), 'me'), 'old');
  assert.equal(myApproval(r([{ login: 'x', counts: true, commit: 'h2' }]), 'me'), null);
});

test('assignee options: assigned first, then triage or more, then the typed login', () => {
  const perms = { zed: 'write', amy: 'triage', me: 'admin', reader: 'read', old: 'write' };
  const logins = (text) => assignOptions(['old', 'guest'], perms, text, 'me').map((o) => `${o.login}${o.assigned ? '*' : ''}${o.other ? '?' : ''}`);
  assert.deepEqual(logins(''), ['old*', 'guest*', 'me', 'amy', 'zed']);
  assert.deepEqual(logins('E'), ['guest*', 'me', 'zed', 'E?']);
  assert.deepEqual(logins('@Amy'), ['amy']);
  assert.deepEqual(logins('reader'), ['reader?']);
});

test('bulk actions: the rows that each action changes, and why the others do not apply', () => {
  const c = { me: 'me', permissions: { 'o/r': { me: 'triage', boss: 'write' } } };
  const rows = [
    row(1), row(2, { is_draft: true }), row(3, { state: 'merged' }), row(4, { author: 'me', is_draft: true }),
    row(5, { assignees: ['x'], user: { pinned: true } }),
  ];
  const plan = (action, logins, ctx = c) => {
    const p = bulkPlan(rows, action, ctx, logins);
    return [nums(p.todo), p.text];
  };
  // Triage closes; draft and ready need write, except on a PR of the user.
  assert.deepEqual(plan('close'), [[1, 2, 4, 5], '1 does not apply (merged: 1)']);
  assert.deepEqual(plan('draft'), [[], '5 do not apply (no permission: 2, draft: 2, merged: 1)']);
  assert.deepEqual(plan('ready'), [[4], '4 do not apply (ready: 2, no permission: 1, merged: 1)']);
  assert.deepEqual(plan('draft', [], { ...c, me: 'boss' }), [[1, 5], '3 do not apply (draft: 2, merged: 1)']);
  assert.deepEqual(plan('pin'), [[1, 2, 3, 4], '1 does not apply (pinned: 1)']);
  assert.deepEqual(nums(bulkPlan(rows, 'unpin', c).todo), [5]);
  assert.deepEqual(nums(bulkPlan(rows, 'assign', c, ['x']).todo), [1, 2, 3, 4]);
  assert.deepEqual(nums(bulkPlan(rows, 'unassign', c, ['x', 'y']).todo), [5]);
  assert.equal(skipReason(row(1), 'close', { me: 'me', permissions: {} }), 'no permission');
});

test('selection: a click toggles, shift-click sets a range, the header selects all or none', () => {
  const keys = ['a', 'b', 'c', 'd', 'e'];
  const s = (set) => [...set].sort().join('');
  let sel = clickSelect(new Set(), keys, 'b', null, false);
  assert.equal(s(sel), 'b');
  sel = clickSelect(sel, keys, 'd', 'b', true);
  assert.equal(s(sel), 'bcd');
  // A range takes the new state of the clicked row, also backwards.
  assert.equal(s(clickSelect(sel, keys, 'c', 'e', true)), 'b');
  // A shift-click with no anchor in the table toggles one row.
  assert.equal(s(clickSelect(sel, keys, 'a', 'gone', true)), 'abcd');
  assert.equal(s(selectAll(sel, keys)), 'abcde');
  assert.equal(s(selectAll(new Set(keys), keys)), '');
  assert.equal(s(selectAll(new Set(), [])), '');
});

test('sync button: step and fill while GitHub is read, a thin line during the git steps and the panel fill', () => {
  const repos = (syncing) => [{ slug: 'o/r', syncing }];
  assert.deepEqual(syncButton({ repos: repos(true), sync: { phase: 'github', step: 'Open PRs', done: 40, total: 160 } }),
    { busy: true, label: 'Open PRs', fill: 0.25, line: null });
  assert.deepEqual(syncButton({ repos: repos(true), sync: { phase: 'github', step: 'Mergeable', done: null, total: null } }),
    { busy: true, label: 'Mergeable', fill: null, line: null });
  assert.equal(syncButton({ repos: repos(true), sync: null }).label, 'Syncing');
  assert.deepEqual(syncButton({ repos: repos(true), sync: { phase: 'git', step: 'Conflicts', done: 1, total: 4 } }),
    { busy: true, label: 'Sync', fill: null, line: 0.25 });
  assert.equal(syncButton({ repos: repos(true), sync: { phase: 'git', step: 'Git fetch', done: null, total: null } }).line, 0);
  assert.deepEqual(syncButton({ repos: repos(false), warm: { done: 0, total: null } }),
    { busy: false, label: 'Sync', fill: null, line: 0 });
  assert.equal(syncButton({ repos: repos(false), warm: { done: 30, total: 120 } }).line, 0.25);
  assert.equal(syncButton({ repos: repos(false), warm: null }).line, null);
  assert.equal(syncButton(null).label, 'Sync');
});

test('time spans and rate limits', () => {
  assert.deepEqual([0.4, 42, 89, 1380, 3600, 7500].map(duration), ['0s', '42s', '1m', '23m', '1h', '2h 5m']);
  const l = { limit: 5000, remaining: 4987, used: 13, reset: NOW / 1000 + 23 * 60 };
  assert.equal(limitText(l, NOW), '4987 / 5000, resets in 23m');
  assert.equal(limitText({ ...l, reset: NOW / 1000 - 5 }, NOW), '4987 / 5000, resets now');
});

test('500 rows filter and sort quickly', () => {
  const big = Array.from({ length: 500 }, (_, i) => row(i, {
    wait_since: daysAgo(i % 50), title: `Title ${i} barrier`, assessment: i % 3 ? asm({ trivial: [yes, no, no][i % 3] }) : null,
  }));
  const s = makeState({ search: 'barrier', sort: [{ col: 'flags', dir: 1 }, { col: 'wait', dir: -1 }], group: 'waiting' });
  const t = performance.now();
  for (let i = 0; i < 20; i++) groupRows(filterSort(big, s, ctx), s.group, ctx);
  const ms = (performance.now() - t) / 20;
  console.log(`     ${ms.toFixed(2)} ms per filter, sort and group of 500 rows`);
  assert.ok(ms < 20);
});

test('latest gives the newest time and skips missing ones', () => {
  assert.equal(latest(null, '2026-12-01T00:00:00Z', undefined, '2026-11-30T23:00:00Z'), '2026-12-01T00:00:00Z');
  assert.equal(latest(undefined, '2026-12-02T00:00:00Z'), '2026-12-02T00:00:00Z');
  assert.equal(latest(null, undefined), null);
});

if (failed) {
  console.log(`${failed} failed`);
  process.exit(1);
}
