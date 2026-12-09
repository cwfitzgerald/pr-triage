// The diff tab: filters by file class, the tree of changed files, and the diff of each file.

import { h, avatar } from './dom.js';
import { fileTree, fileItems, expandGap, splitRows, isGap, hunkIndex, commentPlace, commentTarget, lineText } from './model.js';
import { threadCard } from './discussion.js';
import { editor } from './review.js';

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

const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;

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

/**
 * One file of the diff as `{file, el, add, del, rows, line, show, rebuild, setThreads}`. `env`
 * holds the view options, the chunk observer, the PR and the line picker of review comments.
 */
function fileSection(file, env) {
  const s = { file, items: fileItems(file), threads: [], rows: [] };
  const hunks = hunkIndex(file);
  /** The line at row `i` in column `col` as `{i, col, item, place}`, or null if it takes no comment. */
  s.line = (i, col) => {
    const row = s.rows[i];
    const item = col === 'both' ? row : row?.[col === 'old' ? 'l' : 'r'];
    const place = Array.isArray(item) && commentPlace(hunks, item, col);
    return place ? { i, col, item, place } : null;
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

  let fileLines;
  /** Shows hidden lines of the gap. The first use reads the new file from the server. */
  async function expand(gap, dir, count, status) {
    fileLines ??= fetch(`/api/file/${env.row.repo}/${env.row.number}?commit=${env.head}&path=${encodeURIComponent(file.path)}`)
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
      status.textContent = e.message;
    }
  }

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
  const marks = { LEFT: new Map(), RIGHT: new Map() };
  const markOf = (side, n) => marks[side].get(n) ?? [];

  /**
   * The line numbers, the code and the thread button of one side of the line at row `i`. The last
   * line number holds the button that adds a review comment.
   */
  function half(item, side, i) {
    if (!item) return [h('span', { class: 'ln none' }), h('span', { class: 'code none' })];
    const [kind, old, neu, text] = item;
    const threads = side === 'both' ? [...(kind === '+' ? [] : markOf('LEFT', old)), ...(kind === '-' ? [] : markOf('RIGHT', neu))]
      : side === 'old' ? markOf('LEFT', old) : markOf('RIGHT', neu);
    const cls = side === 'both' || kind === (side === 'old' ? '-' : '+') ? KIND[kind] : '';
    const at = s.line(i, side);
    const add = at && h('button', {
      class: 'cadd', 'aria-label': `Comment on line ${at.place.side[0]}${at.place.line}`,
      title: 'Add a review comment. Drag, or shift-click another line, for more lines.',
      onpointerdown: (e) => env.pick.down(e, s, at), onclick: (e) => env.pick.click(e, s, at),
    }, '+');
    return [
      side !== 'new' && h('span', { class: `ln ${cls}` }, old ?? '', side === 'old' && add),
      side !== 'old' && h('span', { class: `ln ${cls}` }, neu ?? '', add),
      codeCell(text, cls),
      threads.length > 0 && mark(threads, env.open),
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

  /** Makes the chunks again, after a change of the items, the threads or the view options. */
  s.rebuild = () => {
    if (note) return;
    for (const c of inner.children) env.observer.unobserve(c);
    marks.LEFT.clear();
    marks.RIGHT.clear();
    const shown = { LEFT: new Set(), RIGHT: new Set() };
    let widest = 1;
    for (const i of s.items) {
      if (isGap(i)) continue;
      if (i[0] !== '+') shown.LEFT.add(i[1]);
      if (i[0] !== '-') shown.RIGHT.add(i[2]);
      widest = Math.max(widest, i[1] ?? 0, i[2] ?? 0);
    }
    // A thread on a line that the diff does not show goes to the head of the file.
    const rest = [];
    for (const t of s.threads) {
      if (t.outdated || !shown[t.side]?.has(t.line)) rest.push(t);
      else marks[t.side].set(t.line, [...markOf(t.side, t.line), t]);
    }
    loose.replaceChildren(...(rest.length ? [mark(rest, env.open)] : []));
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
  s.setThreads = (threads) => {
    s.threads = threads;
    s.rebuild();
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
 * The nodes of the diff tab for the response of `/api/diff`. `discussion` is the promise of the
 * response of `/api/discussion`; its inline threads show as buttons on their lines. `rv` is the
 * review state: the tab makes new review comments with it, and takes later discussions from it.
 */
export function renderDiff(data, row, discussion, rv) {
  const options = Object.fromEntries(Object.entries(OPTIONS).map(([k, [key, def]]) => [k, (localStorage.getItem(key) ?? def) === '1']));
  const scroller = h('div', { class: 'dscroll' });
  // A chunk gets its rows near the view and loses them away from it. It keeps its height.
  const observer = new IntersectionObserver((entries) => {
    for (const { target: chunk, isIntersecting } of entries) {
      if (isIntersecting && !chunk.firstChild) {
        chunk.append(...chunk.fill());
        chunk.style.height = '';
        place();
      } else if (!isIntersecting && chunk.firstChild && chunk.offsetHeight) {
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
    const a = anchor.getBoundingClientRect();
    const area = scroller.getBoundingClientRect();
    const width = Math.min(600, area.width - 16);
    const below = window.innerHeight - a.bottom;
    const up = below < 240 && a.top > below;
    Object.assign(pop.style, {
      width: `${width}px`,
      left: `${Math.max(area.left + 8, Math.min(a.right, area.right - 8) - width)}px`,
      top: up ? 'auto' : `${a.bottom + 2}px`,
      bottom: up ? `${window.innerHeight - a.top + 2}px` : 'auto',
      maxHeight: `${(up ? a.top : below) - 12}px`,
    });
  };
  pop.addEventListener('toggle', (e) => { if (e.newState === 'closed') open.anchor = null; });
  scroller.addEventListener('scroll', () => {
    if (pop.matches(':popover-open')) pop.hidePopover();
    requestAnimationFrame(place);
  });

  // The lines of the new review comment: `{s, a, b}`, two lines of one column of one file.
  let sel = null;
  /** The draft key of the open editor of a new comment, or null. */
  let composing = null;
  /** True after a drag from the add button moved to another line. */
  let dragged = false;
  const cbox = h('div', { class: 'tpop cbox', hidden: true });
  const span = () => [Math.min(sel.a.i, sel.b.i), Math.max(sel.a.i, sel.b.i)];
  const rowAt = (i) => sel.s.el.querySelector(`[data-i="${i}"]`);

  /** Marks the selected lines that have elements. */
  const paint = () => {
    for (const el of scroller.querySelectorAll('.sel')) el.classList.remove('sel');
    if (!sel) return;
    const [lo, hi] = span();
    for (let i = lo; i <= hi; i++) {
      const el = rowAt(i);
      (sel.a.col === 'both' ? el : el?.querySelector(`[data-col="${sel.a.col}"]`))?.classList.add('sel');
    }
  };
  /** Moves the end of the selection to `at`, if it is in the same column and hunk. */
  const extend = (s, at) => {
    if (sel?.s !== s || sel.a.col !== at.col || !commentTarget(sel.a, at)) return false;
    sel.b = at;
    return true;
  };
  const select = (s, at, shift) => {
    if (shift && extend(s, at)) return;
    close();
    sel = { s, a: at, b: at };
  };
  /** Closes the editor of a new comment. Its text stays in the drafts. */
  function close() {
    composing = null;
    cbox.hidden = true;
    sel = null;
    paint();
  }

  /** Places the editor below the last selected line, or above the first. It hides while they are out of view. */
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
    const width = Math.min(600, area.width - 16);
    const below = area.bottom - last.bottom;
    const up = below < cbox.offsetHeight + 8 && first.top - area.top > below;
    Object.assign(cbox.style, {
      width: `${width}px`,
      left: `${Math.max(area.left + 8, Math.min(area.left + 48, area.right - 8 - width)) - box.left}px`,
      top: up ? 'auto' : `${last.bottom + 2 - box.top}px`,
      bottom: up ? `${box.bottom - first.top + 2}px` : 'auto',
    });
  }

  /** The text of the new lines of the selection, as a GitHub suggestion. */
  const suggestion = () => {
    const [lo, hi] = span();
    const lines = [];
    for (let i = lo; i <= hi; i++) {
      const at = sel.s.line(i, sel.a.col);
      if (at?.place.side === 'RIGHT') lines.push(lineText(at.item));
    }
    return `\`\`\`suggestion\n${lines.join('\n')}\n\`\`\`\n`;
  };

  /** Opens the editor of a new comment on the selected lines. */
  function compose() {
    const target = commentTarget(sel.a, sel.b);
    const one = !target.start_line;
    const key = `new:${sel.s.file.path}:${one ? '' : `${target.start_side}${target.start_line}-`}${target.side}${target.line}`;
    // A change of the lines keeps the text.
    if (composing && composing !== key) rv.moveDraft(composing, key);
    composing = key;
    const where = one ? `line ${target.side[0]}${target.line}` : `lines ${target.start_side[0]}${target.start_line} to ${target.side[0]}${target.line}`;
    const body = { head: data.head, path: sel.s.file.path, line: target.line, side: target.side, ...(!one && { start_line: target.start_line, start_side: target.start_side }) };
    const suggest = h('button', {
      title: 'Insert a suggestion with the selected lines',
      onclick: () => {
        ed.area.setRangeText(suggestion(), ed.area.selectionStart, ed.area.selectionEnd, 'end');
        ed.area.dispatchEvent(new Event('input'));
        ed.area.focus();
      },
    }, 'Suggest');
    const ed = editor(rv, key, {
      label: 'Add review comment', placeholder: 'Leave a comment', cancel: close,
      send: async (text) => {
        const out = await rv.post('thread', { ...body, body: text });
        if (!out.error) close();
        return out;
      },
      extra: [target.side === 'RIGHT' && (one || target.start_side === 'RIGHT') && suggest],
    });
    cbox.replaceChildren(h('div', { class: 'apop-title' }, `Comment on ${where} of `, h('code', null, sel.s.file.path)), ed);
    cbox.hidden = false;
    place();
    ed.area.focus();
  }

  /** The line picker of new review comments: a press on an add button, a drag, a click or a shift-click. */
  const picker = {
    marked: (s, i, col) => sel?.s === s && sel.a.col === col && i >= span()[0] && i <= span()[1],
    down(e, s, at) {
      if (e.button !== 0) return;
      // No text selection while the pointer drags over lines.
      e.preventDefault();
      select(s, at, e.shiftKey);
      dragged = false;
      paint();
      const button = e.currentTarget;
      button.setPointerCapture(e.pointerId);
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
        button.removeEventListener('pointermove', move);
        if (dragged) compose();
      }, { once: true });
    },
    click(e, s, at) {
      // A click after a drag only ends the drag. A key press has no pointer press before it.
      if (e.detail && dragged) return void (dragged = false);
      if (!e.detail) {
        select(s, at, e.shiftKey);
        paint();
      }
      compose();
    },
    /** Closes the editor if its lines are in `s`, or if `s` is not given. */
    drop: (s) => (!s || sel?.s === s) && close(),
  };

  const env = { options, observer, open, row, head: data.head, pick: picker };
  const sections = data.files.map((f) => fileSection(f, env));
  scroller.append(...sections.map((s) => s.el));
  /** Gives the inline threads of a discussion response to the files and to an open thread box. */
  const showThreads = (d) => {
    const threads = d.items.filter((i) => i.kind === 'thread');
    const byPath = Map.groupBy(threads, (t) => t.path);
    for (const s of sections) if (byPath.has(s.file.path) || s.threads.length) s.setThreads(byPath.get(s.file.path) ?? []);
    if (!pop.matches(':popover-open')) return;
    const byId = new Map(threads.map((t) => [t.id, t]));
    const shown = open.ids.map((id) => byId.get(id)).filter(Boolean);
    if (shown.length) pop.replaceChildren(...shown.map((t) => threadCard(t, Date.now(), true, rv)));
    else pop.hidePopover();
  };
  discussion.then(showThreads, () => {});
  rv.onThreads = showThreads;
  rv.head = data.head;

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

  const bar = h('div', { class: 'dbar' }, chips, total, h('span', { class: 'spacer' }), buttons.split, buttons.wrap,
    h('code', { class: 'muted', title: `Merge base ${data.merge_base}\nHead ${data.head}` }, data.head.slice(0, 7)));
  return [bar, tree, sections.length ? scroller : h('p', { class: 'muted pad' }, 'The PR changes no file.'), pop, cbox];
}
