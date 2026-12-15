// The diff tab: filters by file class, the tree of changed files, and the diff of each file.

import { h, avatar, placeBox, age } from './dom.js';
import { fileTree, fileItems, expandGap, splitRows, isGap, hunkIndex, commentPlace, commentTarget, lineText, plural, suggestion, threadDraft, draftMatches, targetLines, prLines, prPlace, commitLines, commitTarget, rangeHeld } from './model.js';
import { threadCard } from './discussion.js';
import { replyEditor } from './review.js';
import { makeAgent } from './agent.js';

const CLASSES = [['source', 'Source'], ['generated', 'Generated'], ['test', 'Test']];
/** Height of one diff line that does not wrap, and the estimate for one that does. */
const LINE_PX = 20;
/** Rows of one chunk. Only the chunks near the view have elements. */
const CHUNK = 100;
/** Hidden lines that one click shows. */
const STEP = 20;
/** Storage key and default of each view option. */
const OPTIONS = { split: ['pr-triage.diff-split', '0'], wrap: ['pr-triage.diff-wrap', '1'] };
const KIND = { '+': 'add', '-': 'del', ' ': '' };

/** Added and removed line counts in two columns. */
const counts = (add, del) => h('span', { class: 'pm' }, h('span', { class: 'add' }, add > 0 && `+${add}`), h('span', { class: 'del' }, del > 0 && `−${del}`));

function codeCell(text, cls) {
  const el = h('span', { class: `code ${cls}` });
  if (typeof text === 'string') el.textContent = text;
  else for (const [c, t] of text) el.append(c ? h('span', { class: `s-${c}` }, t) : t);
  return el;
}

/** The button that stands for the inline threads of one line. */
function mark(threads, open) {
  const first = threads[0].comments[0];
  const n = threads.reduce((k, t) => k + t.comments.length + t.more_comments, 0);
  // The press that closes the box of this button must not open it again.
  let wasOpen = false;
  const pending = threads.some((t) => t.pending);
  return h('button', {
    class: `tmark${threads.every((t) => t.resolved || t.outdated) ? ' closed' : ''}${pending ? ' pending' : ''}`,
    title: `${plural(n, 'comment')}${pending ? ', pending' : ''}`,
    onpointerdown: (e) => { wasOpen = open.anchor === e.currentTarget; },
    onclick: (e) => wasOpen || open(e.currentTarget, threads),
  }, avatar(first.author, first.avatar), n > 1 && String(n));
}

/** The keys (`LEFT10`, `RIGHT12`) of the lines of a row: its threads and drafts are on them. */
function rowKeys(row) {
  if (isGap(row) && 'l' in row) return [row.l && `LEFT${row.l[1]}`, row.r && `RIGHT${row.r[2]}`].filter(Boolean);
  if (isGap(row) || row[0] === '\\') return [];
  return [row[0] !== '+' && `LEFT${row[1]}`, row[0] !== '-' && `RIGHT${row[2]}`].filter(Boolean);
}

/**
 * One file of the diff as `{file, el, add, del, rows, line, target, native, find, show, rebuild,
 * setThreads, setDrafts, chunk}`. `env` holds the view options, the chunk observer, the PR, the
 * line picker of review comments, `canComment`, `flash`, and for the diff of one commit the PR
 * diff lines in `pr`. A file of a commit has a line map (`file.map`): its review comments go on the PR diff.
 */
function fileSection(file, env) {
  // `drafted` maps the key of each line of a draft (`RIGHT12`) to the draft as `[key, target]`.
  const s = { file, items: fileItems(file), threads: [], rows: [], drafted: new Map() };
  const hunks = hunkIndex(file);
  const back = file.map && commitLines(env.pr, file.map);
  /**
   * The line at row `i` in column `col` as `{i, col, item, place, pr}`, or null if it is not a
   * line of a hunk. `pr` is its place in the PR diff as `prPlace` gives it.
   */
  s.line = (i, col) => {
    const row = s.rows[i];
    const item = col === 'both' ? row : row?.[col === 'old' ? 'l' : 'r'];
    const place = Array.isArray(item) && commentPlace(hunks, item, col);
    if (!place) return null;
    return { i, col, item, place, pr: back ? prPlace(env.pr, file.map, place.side, place.line) : { path: file.path, i, place } };
  };
  /**
   * The PR diff target of a comment from line `a` to line `b` as `[path, target]`, or null if GitHub
   * takes no such comment. In a commit, the selected lines must hold each line of the PR diff range.
   */
  s.target = (a, b) => {
    const t = a.pr.place && b.pr.place && a.pr.path === b.pr.path && commentTarget(a.pr, b.pr);
    if (!t) return null;
    const images = [];
    for (let i = Math.min(a.i, b.i); back && i <= Math.max(a.i, b.i); i++) images.push(s.line(i, a.col)?.pr);
    if (back && !rangeHeld(env.pr, a.pr, b.pr, t, images.filter((p) => p?.place))) {
      env.flash('A later commit adds or changes lines in this range, so the range on the PR diff holds lines that are not selected. Select fewer lines, or comment in the diff of all commits.');
      return null;
    }
    return [a.pr.path, t];
  };
  /** The PR diff target `t` on the lines of this file, or null if it is not on them. */
  s.native = (t) => (back ? commitTarget(back, t) : t.path === file.path ? t : null);
  /** The line of column `col` on `side` at `line`. In the unified view a context line is also on `LEFT` with its old number. */
  s.find = (side, line, col) => {
    for (let i = 0; i < s.rows.length; i++) {
      const p = s.line(i, col)?.place;
      if (p && ((p.side === side && p.line === line) || (col === 'both' && side === 'LEFT' && p.old === line))) return s.line(i, col);
    }
    return null;
  };
  const lines = s.items.filter((i) => !isGap(i));
  s.add = lines.filter((l) => l[0] === '+').length;
  s.del = lines.filter((l) => l[0] === '-').length;
  const note = file.binary ? 'Binary file.' : !file.hunks.length ? 'No change of content.' : null;
  const inner = h('div', { class: 'dinner' });
  const body = h('div', { class: note ? 'dbody muted pad' : 'dbody' }, note ?? inner);
  const loose = h('span', { class: 'dmarks' });
  const toggle = h('button', { class: 'caret', title: 'Show or hide the file', 'aria-expanded': 'true', onclick: () => s.show(body.hidden) });
  s.el = h('section', { class: 'dfile' },
    h('div', { class: 'dhead' }, toggle,
      h('span', { class: 'dpath' }, file.old_path && `${file.old_path} → `, file.path),
      file.status !== 'modified' && h('span', { class: `chip fs-${file.status}` }, file.status),
      file.class !== 'source' && h('span', { class: 'chip' }, file.class),
      loose, h('span', { class: 'spacer' }), counts(s.add, s.del)),
    body);
  s.show = (on) => {
    body.hidden = !on;
    toggle.setAttribute('aria-expanded', String(on));
  };

  let fileLines = file.lines;
  /** Shows hidden lines of the gap. The first use reads the new file from the server. */
  async function expand(gap, dir, count, status = null) {
    fileLines ??= fetch(`api/file/${env.row.repo}/${env.row.number}?commit=${env.head}&path=${encodeURIComponent(file.path)}`)
      .then(async (res) => {
        const data = await res.json();
        if (!res.ok) throw new Error(data.error ?? res.statusText);
        return data.lines;
      });
    try {
      s.items = expandGap(s.items, gap, dir, count, await fileLines);
      env.pick.drop(s);
      s.rebuild();
    } catch (e) {
      fileLines = undefined;
      if (status) status.textContent = e.message;
      else env.flash(e.message);
    }
  }

  /** Reveal the context around a finding outside the initial hunks. */
  s.reveal = async (line) => {
    const gap = s.items.find((g) => isGap(g) && g.a <= line && line < g.b);
    if (!gap) return;
    const up = gap.b - line < line - gap.a;
    await expand(gap, up ? 'up' : 'down', (up ? gap.b - line : line - gap.a) + STEP);
  };

  function gapRow(gap) {
    const n = gap.b - gap.a;
    const status = h('span', null, `${plural(n, 'line')} hidden`);
    const button = (dir, count, label, title) => h('button', { title, onclick: () => expand(gap, dir, count, status) }, label);
    // The gap at the top of the file has no lines above it, and the gap at the end has none below.
    const steps = n > STEP && [
      gap.a > 1 && button('down', STEP, `↓ ${STEP}`, `Show the next ${STEP} lines`),
      gap.b <= file.new_lines && button('up', STEP, `↑ ${STEP}`, `Show the ${STEP} lines before the change`),
    ];
    return h('div', { class: 'dgap' }, steps, button('down', n, 'All', 'Show all hidden lines'), status, h('span', { class: 'dgap-label' }, gap.label));
  }

  // The threads of each line, by side and line number.
  let entries = env.annotations, annotations = new Map();
  const marks = { LEFT: new Map(), RIGHT: new Map() };
  const markOf = (side, n) => marks[side].get(n) ?? [];

  /**
   * The line numbers, the code and the thread button of one side of the line at row `i`. The last
   * line number holds the button that adds a review comment; it is marked if the line has a draft.
   */
  function half(item, side, i) {
    if (!item) return [h('span', { class: 'ln none' }), h('span', { class: 'code none' })];
    const [kind, old, neu, text] = item;
    const threads = side === 'both' ? [...(kind === '+' ? [] : markOf('LEFT', old)), ...(kind === '-' ? [] : markOf('RIGHT', neu))]
      : side === 'old' ? markOf('LEFT', old) : markOf('RIGHT', neu);
    const cls = side === 'both' || kind === (side === 'old' ? '-' : '+') ? KIND[kind] : '';
    const line = env.canComment ? s.line(i, side) : null;
    const at = line?.pr.place && line;
    // A line of a commit that has no place in the PR diff tells why it takes no comment.
    const why = line?.pr.why && { class: `ln ${cls} nomap`, title: `${line.pr.why} Review comments go on the PR diff, so this line takes none here.` };
    const drafted = at && s.drafted.has(`${at.place.side}${at.place.line}`);
    const add = at && h('button', {
      class: drafted ? 'cadd drafted' : 'cadd', 'aria-label': `Comment on ${at.place.side === 'LEFT' ? 'old' : 'new'} line ${at.place.line}`,
      title: drafted ? 'You have an unsent comment here. Click to open it.' : 'Add a review comment. Drag, or shift-click another line, for more lines.',
    }, '+');
    const keys = side === 'both' ? rowKeys(item) : [side === 'old' ? 'LEFT' + old : 'RIGHT' + neu];
    const edits = annotations.size ? [...new Set(keys.flatMap((k) => annotations.get(k) ?? []))] : [];
    const edit = (entry, left) => h('button', {
      class: left ? 'batch-pencil' : 'batch-mark', title: entry.title,
      'aria-label': entry.title, onclick: (e) => entry.open(e.currentTarget),
    }, left ? '✎' : entry.label);
    const pencil = edits.length > 0 && edit(edits[0], true);
    const code = codeCell(text, cls);
    const tools = env.decorate?.(file, item, side, code, add);
    const marks = [tools, edits.map((entry) => edit(entry, false)), threads.length > 0 && mark(threads, env.open)];
    return [
      side !== 'new' && h('span', (side === 'old' && why) || { class: `ln ${cls}` }, old ?? '', side === 'old' && add, side === 'old' && pencil),
      side !== 'old' && h('span', why || { class: `ln ${cls}` }, neu ?? '', add, pencil),
      code, tools ? h('span', { class: 'line-tools' }, marks) : marks,
    ];
  }

  function rowEl(row, i) {
    if (isGap(row) && 'a' in row) return gapRow(row);
    const sel = (col) => env.pick.marked(s, i, col);
    if (isGap(row)) {
      return h('div', { class: 'dl', 'data-i': i },
        h('span', { class: sel('old') ? 'half sel' : 'half', 'data-col': 'old' }, half(row.l, 'old', i)),
        h('span', { class: sel('new') ? 'half sel' : 'half', 'data-col': 'new' }, half(row.r, 'new', i)));
    }
    if (row[0] === '\\') return h('div', { class: 'dl nonl' }, row[3]);
    return h('div', { class: sel('both') ? 'dl sel' : 'dl', 'data-i': i, 'data-col': 'both' }, half(row, 'both', i));
  }

  /** Puts the threads on their lines, and a thread on a line that the diff does not show in the head of the file. */
  function placeThreads() {
    marks.LEFT.clear();
    marks.RIGHT.clear();
    const shown = { LEFT: new Set(), RIGHT: new Set() };
    for (const i of s.items) {
      if (isGap(i)) continue;
      if (i[0] !== '+') shown.LEFT.add(i[1]);
      if (i[0] !== '-') shown.RIGHT.add(i[2]);
    }
    const rest = [];
    for (const t of s.threads) {
      // The line of the thread in this file. A thread of a commit file is on a line that maps to its place.
      const n = back ? (!t.outdated && back.get(`${t.side}${t.line} ${t.path}`)) : !t.outdated && t.line;
      if (n && shown[t.side]?.has(n)) marks[t.side].set(n, [...markOf(t.side, n), t]);
      else if (!back) rest.push(t);
    }
    loose.replaceChildren(...(rest.length ? [mark(rest, env.open)] : []));
  }

  /** Makes the rows with elements again if they hold a line with one of the keys. The heights stay. */
  function update(keys) {
    if (!keys.size) return;
    for (const el of inner.querySelectorAll('.dl[data-i]')) {
      const i = Number(el.dataset.i);
      if (!rowKeys(s.rows[i]).some((k) => keys.has(k))) continue;
      const next = rowEl(s.rows[i], i);
      if (el.contains(env.open.anchor)) env.open.anchor = next.querySelector('.tmark');
      el.replaceWith(next);
    }
  }

  /** Map private notes and comment drafts to the lines visible in this commit. */
  function placeAnnotations() {
    annotations = new Map();
    for (const entry of entries) {
      const t = entry.target;
      const local = t.commit !== undefined
        ? t.commit === (env.commit ?? null) && t.path === file.path && t
        : s.native(t);
      if (!local) continue;
      const keys = local.start_line == null ? [local.side + local.line] : targetLines(s.items, local);
      for (const k of keys) {
        if (!annotations.has(k)) annotations.set(k, []);
        annotations.get(k).push(entry);
      }
    }
  }
  s.refreshAnnotations = (next) => {
    entries = next;
    const before = annotations;
    placeAnnotations();
    update(new Set([...before.keys(), ...annotations.keys()]));
  };

  /** Makes the chunks again, after a change of the items or the view options. */
  s.rebuild = () => {
    if (note) return;
    for (const c of inner.children) env.observer.unobserve(c);
    placeThreads();
    placeAnnotations();
    const widest = s.items.reduce((w, i) => (isGap(i) ? w : Math.max(w, i[1] ?? 0, i[2] ?? 0)), 1);
    inner.style.setProperty('--lnw', `${String(widest).length + 2}ch`);
    const rows = s.rows = env.options.split ? splitRows(s.items) : s.items;
    inner.replaceChildren();
    for (let i = 0; i < rows.length; i += CHUNK) {
      const chunk = h('div', { class: 'dchunk', style: `height:${Math.min(CHUNK, rows.length - i) * LINE_PX}px` });
      chunk.fill = () => rows.slice(i, i + CHUNK).map((row, k) => rowEl(row, i + k));
      inner.append(chunk);
      env.observer.observe(chunk);
    }
  };
  /** The chunk element that holds row `i`. */
  s.chunk = (i) => inner.children[Math.floor(i / CHUNK)];
  /** Shows a new list of threads. Only the rows whose threads changed are made again. */
  s.setThreads = (threads) => {
    const sig = (side, n) => JSON.stringify(markOf(side, n));
    const before = new Map([...Object.entries(marks)].flatMap(([side, m]) => [...m.keys()].map((n) => [`${side}${n}`, sig(side, n)])));
    s.threads = threads;
    if (note) return;
    placeThreads();
    const after = new Map([...Object.entries(marks)].flatMap(([side, m]) => [...m.keys()].map((n) => [`${side}${n}`, sig(side, n)])));
    update(new Set([...before.keys(), ...after.keys()].filter((k) => before.get(k) !== after.get(k))));
  };
  /** Marks each line of the drafts of new threads in the file, given as `[key, target]`. */
  s.setDrafts = (drafts) => {
    const next = new Map(drafts.flatMap((d) => {
      const t = s.native(d[1]);
      return t ? targetLines(s.items, t).map((k) => [k, d]) : [];
    }));
    const changed = new Set([...next.keys(), ...s.drafted.keys()].filter((k) => next.get(k)?.[0] !== s.drafted.get(k)?.[0]));
    s.drafted = next;
    if (!note) update(changed);
  };
  return s;
}

function treeList(node, onPick) {
  return h('ul', null,
    node.dirs.map((d) => h('li', null, h('details', { open: true }, h('summary', null, d.name), treeList(d, onPick)))),
    node.files.map(({ name, file: s }) => h('li', null, h('button', { class: `tfile fs-${s.file.status}`, title: s.file.path, onclick: () => onPick(s) },
      h('span', { class: 'tname' }, name), counts(s.add, s.del)))));
}

/**
 * The nodes of a diff for the response of `/api/diff`, or of `/api/commit` with `view` as `{pr,
 * commit}`: the PR diff lines from `prLines` and the commit. `rv` is the review state: the diff
 * makes new review comments with it, and shows the inline threads of its discussion as buttons on
 * their lines. `extras` can add tools to a line and receive the file sections for navigation.
 */
export function renderDiff(data, row, rv, view = null, extras = {}) {
  const revision = { head: data.head, merge_base: data.merge_base };
  const options = Object.fromEntries(Object.entries(OPTIONS).map(([k, [key, def]]) => [k, (localStorage.getItem(key) ?? def) === '1']));
  const scroller = h('div', { class: 'dscroll' });
  // One frame places the editor after a scroll, a fill or a change of size.
  let queued = false;
  const queue = () => {
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => {
      queued = false;
      place();
    });
  };
  const fill = (chunk) => {
    chunk.append(...chunk.fill());
    chunk.style.height = '';
  };
  // A chunk gets its rows near the view and loses them away from it. It keeps its height, and it
  // keeps its rows while they hold the focus or the start of a drag.
  const observer = new IntersectionObserver((entries) => {
    for (const { target: chunk, isIntersecting } of entries) {
      if (isIntersecting && !chunk.firstChild) {
        fill(chunk);
        queue();
      } else if (!isIntersecting && chunk.firstChild && chunk.offsetHeight && !chunk.contains(document.activeElement) && !chunk.contains(picker.anchor)) {
        chunk.style.height = `${chunk.offsetHeight}px`;
        chunk.replaceChildren();
      }
    }
  }, { root: scroller, rootMargin: '1500px 0px' });

  const pop = h('div', { class: 'tpop', popover: 'auto' });
  /** Shows the threads in a box over the code, below the button or above it. */
  const open = (anchor, threads) => {
    pop.replaceChildren(...threads.map((t) => threadCard(t, Date.now(), true, rv)));
    pop.showPopover();
    open.anchor = anchor;
    open.ids = threads.map((t) => t.id);
    placeBox(pop, anchor, { width: 600, align: 'right', within: scroller.getBoundingClientRect() });
  };
  pop.addEventListener('toggle', (e) => { if (e.newState === 'closed') open.anchor = null; });
  scroller.addEventListener('scroll', () => {
    if (pop.matches(':popover-open')) pop.hidePopover();
    queue();
  });
  new ResizeObserver(queue).observe(scroller);

  // The lines of the new review comment: `{s, a, b}`, two lines of one column of one file.
  let sel = null;
  /** The draft key of the open editor of a new comment, or null. */
  let composing = null;
  /** The line `{s, i, col}` of the add button that opened the editor. The focus goes back to it. */
  let opener = null;
  /** True after a drag from the add button moved to another line. */
  let dragged = false;
  const cbox = h('div', { class: 'tpop cbox', hidden: true });
  // An error text changes the height of the editor.
  new ResizeObserver(queue).observe(cbox);
  const span = () => [Math.min(sel.a.i, sel.b.i), Math.max(sel.a.i, sel.b.i)];
  const rowAt = (i) => sel.s.el.querySelector(`[data-i="${i}"]`);
  const addButton = (at) => at?.s.el.querySelector(`[data-i="${at.i}"]`)?.querySelector(`[data-col="${at.col}"] .cadd`);

  /** Marks the selected lines that have elements. */
  const paint = () => {
    for (const el of scroller.querySelectorAll('.sel')) el.classList.remove('sel');
    if (!sel) return;
    const [lo, hi] = span();
    for (const el of sel.s.el.querySelectorAll('.dl[data-i]')) {
      const i = Number(el.dataset.i);
      if (i >= lo && i <= hi) (sel.a.col === 'both' ? el : el.children[sel.a.col === 'old' ? 0 : 1]).classList.add('sel');
    }
  };
  /** Moves the end of the selection to `at`, if it is in the same column and GitHub takes the range. */
  const extend = (s, at) => {
    if (sel?.s !== s || sel.a.col !== at.col || !s.target(sel.a, at)) return false;
    sel.b = at;
    return true;
  };
  const select = (s, at, shift) => {
    if (!(shift && extend(s, at))) {
      close();
      sel = { s, a: at, b: at };
    }
    opener = { s, i: at.i, col: at.col };
  };
  /** Closes the editor of a new comment. Its text stays in the drafts. */
  function close() {
    composing = null;
    cbox.hidden = true;
    sel = null;
    paint();
  }

  /**
   * Places the editor below the last selected line, or above the first, inside the view. It leaves
   * room for the thread buttons at the right if the view is wide enough. It hides while its lines
   * are out of view.
   */
  function place() {
    if (cbox.hidden || !sel) return;
    const [lo, hi] = span();
    const last = rowAt(hi)?.getBoundingClientRect();
    const first = rowAt(lo)?.getBoundingClientRect() ?? last;
    const area = scroller.getBoundingClientRect();
    const shown = last && last.bottom > area.top && first.top < area.bottom;
    cbox.style.visibility = shown ? '' : 'hidden';
    if (!shown) return;
    const box = cbox.offsetParent.getBoundingClientRect();
    const room = area.width - 48 - 64;
    Object.assign(cbox.style, {
      width: `${room >= 320 ? Math.min(600, room) : area.width - 16}px`,
      left: `${area.left + (room >= 320 ? 48 : 8) - box.left}px`,
      maxHeight: `${area.height - 8}px`,
    });
    const height = cbox.offsetHeight;
    const below = area.bottom - last.bottom;
    const above = first.top - area.top;
    const top = below >= height + 4 ? last.bottom + 2 : above >= height + 4 ? first.top - 2 - height
      : below >= above ? area.bottom - 4 - height : area.top + 4;
    cbox.style.top = `${top - box.top}px`;
  }

  /** Opens the editor of a new comment on the selected lines, or of the `draft` `{key, target}` on them. */
  function compose(draft = null) {
    const { key, target } = draft ?? threadDraft(...sel.s.target(sel.a, sel.b), revision);
    const one = target.start_line == null;
    const path = target.path;
    const info = { target, ...revision };
    // A change of the lines keeps the text.
    if (composing && composing !== key) rv.moveDraft(composing, key, info);
    composing = key;
    const where = one ? `line ${target.side[0]}${target.line}` : `lines ${target.start_side[0]}${target.start_line} to ${target.side[0]}${target.line}`;
    const [lo, hi] = span();
    const lines = [], text = [];
    for (let i = lo; i <= hi; i++) {
      const at = sel.s.line(i, sel.a.col);
      if (at) text.push(at.item[0] + lineText(at.item));
      if (at?.place.side === 'RIGHT' && at.pr.place) lines.push(lineText(at.item));
    }
    const suggest = h('button', {
      title: 'Insert a suggestion with the selected lines',
      onclick: () => {
        ed.area.setRangeText(suggestion(lines), ed.area.selectionStart, ed.area.selectionEnd, 'end');
        ed.area.dispatchEvent(new Event('input'));
        ed.area.focus();
      },
    }, 'Suggest');
    const from = opener;
    const label = `${path} · ${where} · ${(data.commit ?? data.head).slice(0, 7)}`;
    const source = { id: rv.agent?.queued(label) ? label : key, target, label, text: text.join('\n') };
    const ed = replyEditor(rv, key, source, {
      info: () => info,
      close: () => composing === key && close(), back: () => addButton(from)?.focus(),
      send: (text) => rv.post('thread', { ...revision, ...target, body: text }),
      // The selected lines must be the lines of the target, which a commit can lack.
      extra: [target.side === 'RIGHT' && (one || target.start_side === 'RIGHT') && lines.length === (one ? 1 : target.line - target.start_line + 1) && suggest],
    });
    cbox.replaceChildren(h('div', { class: 'apop-title' }, `Comment on ${where} of `, h('code', null, path), view && ' at the head'), ed);
    cbox.hidden = false;
    place();
    ed.area.focus();
  }

  /** The line picker of new review comments: a press on an add button, a drag, a click or a shift-click. */
  const picker = {
    /** The add button where a drag started, while it runs. */
    anchor: null,
    marked: (s, i, col) => sel?.s === s && sel.a.col === col && i >= span()[0] && i <= span()[1],
    /** Closes the editor if its lines are in `s`, or if `s` is not given. */
    drop: (s) => (!s || sel?.s === s) && close(),
  };
  /** The file and the line of an add button. */
  const lineOf = (button) => {
    const s = byEl.get(button.closest('.dfile'));
    return [s, s.line(Number(button.closest('[data-i]').dataset.i), button.closest('[data-col]').dataset.col)];
  };
  scroller.addEventListener('pointerdown', (e) => {
    const button = e.target.closest('.cadd');
    if (!button || e.button !== 0) return;
    const [s, at] = lineOf(button);
    // No text selection while the pointer drags over lines.
    e.preventDefault();
    select(s, at, e.shiftKey);
    dragged = false;
    paint();
    button.setPointerCapture(e.pointerId);
    picker.anchor = button;
    const move = (m) => {
      const el = document.elementFromPoint(m.clientX, m.clientY)?.closest('[data-i]');
      const to = el && s.el.contains(el) && s.line(Number(el.dataset.i), sel.a.col);
      if (to && to.i !== sel.b.i && extend(s, to)) {
        dragged = true;
        paint();
      }
    };
    button.addEventListener('pointermove', move);
    // The capture ends at the pointer release, and also if the button leaves the page.
    button.addEventListener('lostpointercapture', () => {
      picker.anchor = null;
      button.removeEventListener('pointermove', move);
      if (dragged) compose();
    }, { once: true });
  });
  scroller.addEventListener('click', (e) => {
    const button = e.target.closest('.cadd');
    if (!button) return;
    // A click after a drag only ends the drag. A key press has no pointer press before it.
    if (e.detail && dragged) return void (dragged = false);
    const [s, at] = lineOf(button);
    // A click on a line of a draft opens that draft.
    const draft = !e.shiftKey && s.drafted.get(`${at.place.side}${at.place.line}`);
    if (draft) return void rv.compose(...draft);
    if (!e.detail) {
      select(s, at, e.shiftKey);
      paint();
    }
    compose();
  });

  // `head` is the commit of the new side, whose file gives the hidden lines.
  const env = { options, observer, open, row, decorate: extras.decorate, annotations: extras.annotations?.() ?? [], commit: data.commit, head: data.commit ?? data.head, pr: view?.pr, pick: picker, canComment: row.state === 'open', flash: rv.ctx.flash };
  const sections = data.files.map((f) => fileSection(f, env));
  const byEl = new Map(sections.map((s) => [s.el, s]));
  const [subject, ...body] = view?.commit.message.split('\n') ?? [];
  scroller.append(...[
    view && h('div', { class: 'dmsg' }, h('div', { class: 'dmsg-subject' }, subject), body.join('\n').trim()),
    ...sections.map((s) => s.el),
    !sections.length && h('p', { class: 'muted pad' }, view ? 'The commit changes no file.' : 'The PR changes no file.'),
  ].filter(Boolean));
  /** Gives the inline threads of a discussion response and the drafts to the files and to an open thread box. */
  const showThreads = (d) => {
    const threads = d.items.filter((i) => i.kind === 'thread');
    const byPath = Map.groupBy(threads, (t) => t.path);
    const drafts = Map.groupBy(rv.drafts('new:').filter(([, x]) => draftMatches(x, revision)).map(([key, x]) => [key, x.target]), ([, t]) => t.path);
    for (const s of sections) {
      // A file of a commit can show the threads and drafts of any path of the PR diff.
      s.setThreads((view ? threads : byPath.get(s.file.path)) ?? []);
      s.setDrafts((view ? [...drafts.values()].flat() : drafts.get(s.file.path)) ?? []);
    }
    if (!pop.matches(':popover-open')) return;
    const byId = new Map(threads.map((t) => [t.id, t]));
    const shown = open.ids.map((id) => byId.get(id)).filter(Boolean);
    if (shown.length) pop.replaceChildren(...shown.map((t) => threadCard(t, Date.now(), true, rv)));
    else pop.hidePopover();
  };
  rv.onThreads = showThreads;
  rv.head = data.head;
  /** Closes the thread box and the editor; the focus goes back to the add button. True if the editor was open. */
  rv.closeBoxes = () => {
    if (pop.matches(':popover-open')) pop.hidePopover();
    if (cbox.hidden) return false;
    const from = opener;
    close();
    addButton(from)?.focus();
    return true;
  };
  /** Opens the editor of the draft `key` at the lines of its PR diff target `t`. False if the diff does not show them. */
  rv.compose = (key, t) => {
    if (!draftMatches(rv.draft(key), revision) || !draftMatches(revision, rv.revision)) return false;
    const s = sections.find((x) => x.native(t));
    if (!s || !env.canComment) return false;
    const n = s.native(t);
    const col = options.split ? (n.side === 'LEFT' ? 'old' : 'new') : 'both';
    const b = s.find(n.side, n.line, col);
    // In the split view, a range from a removed line to an added line starts in the other column: only its end is marked.
    const a = (n.start_line != null && s.find(n.start_side, n.start_line, col)) || b;
    if (!b) return false;
    if (s.el.hidden) {
      selected.clear();
      for (const c of chips) c.setAttribute('aria-pressed', 'false');
      apply();
    }
    s.show(true);
    const chunk = s.chunk(b.i);
    if (!chunk.firstChild) fill(chunk);
    close();
    sel = { s, a, b };
    opener = { s, i: b.i, col };
    paint();
    rowAt(b.i).scrollIntoView({ block: 'center' });
    compose({ key, target: t });
    return true;
  };

  const selected = new Set();
  const tree = h('nav', { class: 'dtree' });
  const total = h('span', { class: 'muted' });
  // The heights above the file are estimates until its neighbors have their rows, so scroll again then.
  const pick = (s) => {
    s.show(true);
    s.el.scrollIntoView();
    requestAnimationFrame(() => requestAnimationFrame(() => s.el.scrollIntoView()));
  };
  const apply = () => {
    const shown = sections.filter((s) => !selected.size || selected.has(s.file.class));
    for (const s of sections) s.el.hidden = !shown.includes(s);
    tree.replaceChildren(treeList(fileTree(shown.map((s) => ({ path: s.file.path, ...s }))), pick));
    const sum = (k) => shown.reduce((n, s) => n + s[k], 0);
    total.replaceChildren(`${shown.length} of ${sections.length} files `, counts(sum('add'), sum('del')));
    place();
  };
  const chips = CLASSES.map(([cls, label]) => {
    const n = sections.filter((s) => s.file.class === cls).length;
    const b = h('button', { class: 'fbtn', 'aria-pressed': 'false', disabled: n === 0, onclick: () => {
      if (!selected.delete(cls)) selected.add(cls);
      b.setAttribute('aria-pressed', String(selected.has(cls)));
      apply();
    } }, `${label} ${n}`);
    return b;
  });
  apply();

  const buttons = {};
  /** Applies the view options. The file at the top of the view stays there. */
  const layout = () => {
    const top = scroller.getBoundingClientRect().top;
    const anchor = sections.find((s) => !s.el.hidden && s.el.getBoundingClientRect().bottom > top);
    for (const [k, b] of Object.entries(buttons)) b.setAttribute('aria-pressed', String(options[k]));
    // The split view always wraps: one sideways scroll cannot serve two columns.
    buttons.wrap.disabled = options.split;
    scroller.classList.toggle('split', options.split);
    scroller.classList.toggle('d-nowrap', !options.split && !options.wrap);
    picker.drop();
    for (const s of sections) s.rebuild();
    anchor?.el.scrollIntoView();
  };
  for (const [k, label, title] of [['split', 'Split', 'Old and new side by side'], ['wrap', 'Wrap', 'Wrap long lines']]) {
    buttons[k] = h('button', { class: 'fbtn', title, onclick: () => {
      options[k] = !options[k];
      localStorage.setItem(OPTIONS[k][0], options[k] ? '1' : '0');
      layout();
    } }, label);
  }
  layout();
  if (rv.data) showThreads(rv.data);

  const bar = h('div', { class: 'dbar' }, chips, total, h('span', { class: 'spacer' }), buttons.split, buttons.wrap,
    h('code', { class: 'muted', title: `Merge base ${data.merge_base}\nHead ${data.head}` }, data.head.slice(0, 7)));
  extras.ready?.({ sections, scroller, tree, chips, buttons, fill });
  return [bar, tree, scroller, pop, cbox];
}

/**
 * The nodes of the diff tab for the response of `/api/diff`: a bar that picks all commits or one
 * commit, then the diff of the pick. `state` is the panel state of the PR: `state.commit` holds the
 * picked commit, and `state.commitDiffs` the reads of commit diffs, by commit and head.
 */
export function diffTab(data, row, rv, state) {
  const { commits } = data;
  rv.revision = { head: data.head, merge_base: data.merge_base };
  rv.onDrafts?.();
  if (!commits.some((c) => c.sha === state.commit)) state.commit = null;
  state.commitDiffs ??= new Map();
  const pr = prLines(data.files);
  const now = Date.now();
  const label = (c, k) => `${k + 1}. ${c.message.split('\n')[0]} · ${c.sha.slice(0, 7)} · ${c.author} · ${age(c.at, now)}`;
  const picker = h('select', { 'aria-label': 'Commit', onchange: () => show(picker.value || null) },
    h('option', { value: '' }, `All commits (${commits.length})`),
    commits.map((c, k) => h('option', { value: c.sha }, label(c, k))));
  const step = (d) => {
    const b = d < 0 ? prev : next;
    show(commits[commits.findIndex((c) => c.sha === state.commit) + d]?.sha ?? null);
    // The focus stays on the button, or goes to the select if the button is disabled at the end.
    (b.disabled ? picker : b).focus();
  };
  const prev = h('button', { title: 'Previous commit', 'aria-label': 'Previous commit', onclick: () => step(-1) }, '←');
  const next = h('button', { title: 'Next commit', 'aria-label': 'Next commit', onclick: () => step(1) }, '→');
  let pane;
  const agent = makeAgent(row, data, jump, redraw, rv, state);
  rv.agent = agent;
  const extras = { decorate, annotations: agent.annotations, ready: (view) => { pane = view; } };
  const bar = h('div', { class: 'dbar dcommits' }, prev, picker, next, agent.bar);

  // Questions use the displayed revision, including deleted lines and expanded context.
  function decorate(file, item, side, code, add) {
    const old = side === 'old' || item[0] === '-';
    const line = item[old ? 1 : 2];
    const path = old && file.old_path || file.path;
    const revision = state.commit ? state.commit + (old ? '^' : '') : old ? data.merge_base : data.head;
    const label = `${path}:${line} · ${old ? 'old' : 'new'} · ${revision.slice(0, 7)}${revision.endsWith('^') ? '^' : ''}`;
    // A line with an add button has no Ask button: the editor of the add button can queue for AI.
    const ask = h('span', { class: 'line-ask' }, !add && h('button', {
      title: 'Ask AI about ' + label,
      'aria-label': 'Ask AI about ' + label,
      onclick: (e) => {
        const anchor = e.currentTarget;
        const ed = replyEditor(rv, `code:${label}`, {
          label, text: lineText(item),
          target: { path: file.path, side: old ? 'LEFT' : 'RIGHT', line, commit: state.commit ?? null },
        }, {
          close: () => box.hidePopover(), back: () => anchor.focus(),
        });
        const box = h('div', { class: 'tpop cbox', popover: 'auto' }, h('code', null, label), ed);
        anchor.closest('#panel').append(box);
        box.ontoggle = (event) => { if (event.newState === 'closed') box.remove(); };
        box.showPopover();
        placeBox(box, anchor, { width: 500, align: 'right' });
        ed.area.focus();
      },
    }, 'Ask AI…'));
    if (old || state.commit) return ask;
    code.dataset.reviewLine = line;
    return [ask, agent.markers(path, line)];
  }

  function redraw(onlyAnnotations = false) {
    if (!pane) return;
    const entries = onlyAnnotations && agent.annotations();
    for (const s of pane.sections) {
      if (onlyAnnotations) {
        s.refreshAnnotations(entries);
        continue;
      }
      for (const code of s.el.querySelectorAll('.code[data-review-line]')) {
        for (const mark of code.parentElement.querySelectorAll('[data-agent-mark]')) mark.remove();
        code.parentElement.querySelector('.line-ask').after(...agent.markers(s.file.path, Number(code.dataset.reviewLine)));
      }
    }
  }

  async function jump(finding) {
    if (!finding.path || !finding.line) return null;
    if (state.commit) await show(null);
    const view = pane;
    const s = view?.sections.find((s) => s.file.path === finding.path);
    if (!s || !s.rows.length) return null;
    if (s.el.hidden) for (const chip of view.chips) if (chip.getAttribute('aria-pressed') === 'true') chip.click();
    s.show(true);
    await s.reveal(finding.line);
    if (pane !== view || !bar.isConnected) return null;
    const i = s.rows.findIndex((r) => (isGap(r) ? r.r : r)?.[2] === finding.line);
    if (i < 0) return null;
    const chunk = s.chunk(i);
    if (!chunk.firstChild) view.fill(chunk);
    const code = chunk.querySelector(`.code[data-review-line="${finding.line}"]`);
    if (!code) return null;
    code.scrollIntoView({ block: 'center' });
    await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    if (!code.isConnected) return null;
    code.scrollIntoView({ block: 'center' });
    return code.parentElement.querySelector('[data-agent-mark], .batch-mark') ?? code;
  }
  let nodes = [h('p', { class: 'muted pad' }, 'Loading.')];
  let token = null;

  /** Shows the nodes of a diff, or of a failed read, below the bar. */
  const put = (list) => {
    for (const n of nodes) n.remove();
    nodes = list;
    bar.after(...nodes);
  };
  /** The commit diff of `sha`. A failed read is not kept. */
  const read = (sha) => {
    const key = `${sha} ${data.head} ${data.merge_base}`;
    if (!state.commitDiffs.has(key)) {
      state.commitDiffs.set(key, fetch(`api/commit/${row.repo}/${row.number}?sha=${sha}`).then(async (res) => {
        const out = await res.json();
        if (!res.ok) throw new Error(out.error ?? res.statusText);
        // The map is to the PR diff that the tab shows.
        if (out.head !== data.head || out.merge_base !== data.merge_base) throw new Error('The PR diff changed. Read the panel again (↻).');
        return out;
      }).catch((e) => {
        state.commitDiffs.delete(key);
        throw e;
      }));
    }
    return state.commitDiffs.get(key);
  };
  /** Shows the diff of the commit `sha`, or of all commits for null. The newest pick wins. */
  async function show(sha) {
    const k = commits.findIndex((c) => c.sha === sha);
    state.commit = sha;
    picker.value = sha ?? '';
    picker.title = picker.selectedOptions[0].textContent;
    prev.disabled = sha == null;
    next.disabled = k === commits.length - 1;
    rv.closeBoxes?.();
    const mine = token = {};
    Object.assign(rv, { compose: null, onThreads: null, closeBoxes: null });
    pane = null;
    agent.hide();
    if (sha == null) {
      put(renderDiff(data, row, rv, null, extras));
      const close = rv.closeBoxes;
      rv.closeBoxes = () => close() || agent.hide();
      return;
    }
    for (const n of nodes) {
      n.classList.add('loading');
      n.inert = true;
    }
    let found;
    try {
      found = await read(sha);
    } catch (e) {
      if (token !== mine || !bar.isConnected) return;
      put([h('p', { class: 'bad pad' }, e.message)]);
      // No diff shows, so remove the hooks of the old diff.
      Object.assign(rv, { compose: null, onThreads: null, closeBoxes: null });
      return;
    }
    // A tab that a newer read of the panel replaced changes nothing.
    if (token !== mine || !bar.isConnected) return;
    put(renderDiff(found, row, rv, { pr, commit: commits[k] }, extras));
    // A draft that the commit does not show opens in the diff of all commits.
    const compose = rv.compose;
    rv.compose = (key, t) => compose(key, t) || (show(null), rv.compose(key, t));
  }

  // The panel puts the bar into the tab before the microtask runs, unless a newer read replaced it.
  queueMicrotask(() => {
    if (!bar.isConnected) return;
    show(state.commit);
    agent.start(state.showAgent);
  });
  return [bar, ...nodes, agent.rail, ...agent.popups];
}
