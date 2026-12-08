// The diff tab: filters by file class, the tree of changed files, and the diff of each file.

import { h, avatar } from './dom.js';
import { fileTree, fileItems, expandGap, splitRows, isGap } from './model.js';
import { threadCard } from './discussion.js';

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
  return h('button', {
    class: threads.every((t) => t.resolved || t.outdated) ? 'tmark closed' : 'tmark', title: plural(n, 'comment'),
    onpointerdown: (e) => { wasOpen = open.anchor === e.currentTarget; },
    onclick: (e) => wasOpen || open(e.currentTarget, threads),
  }, avatar(first.author, first.avatar), n > 1 && String(n));
}

/**
 * One file of the diff as `{file, el, add, del, show, rebuild, setThreads}`. `env` holds the view
 * options, the chunk observer and the PR.
 */
function fileSection(file, env) {
  const s = { file, items: fileItems(file), threads: [] };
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

  /** The line number, the code and the thread button of one side of a line. */
  function half(item, side) {
    if (!item) return [h('span', { class: 'ln none' }), h('span', { class: 'code none' })];
    const [kind, old, neu, text] = item;
    const threads = side === 'both' ? [...(kind === '+' ? [] : markOf('LEFT', old)), ...(kind === '-' ? [] : markOf('RIGHT', neu))]
      : side === 'old' ? markOf('LEFT', old) : markOf('RIGHT', neu);
    const cls = side === 'both' || kind === (side === 'old' ? '-' : '+') ? KIND[kind] : '';
    return [
      side !== 'new' && h('span', { class: `ln ${cls}` }, old ?? ''),
      side !== 'old' && h('span', { class: `ln ${cls}` }, neu ?? ''),
      codeCell(text, cls),
      threads.length > 0 && mark(threads, env.open),
    ];
  }

  function rowEl(row) {
    if (isGap(row) && 'a' in row) return gapRow(row);
    if (isGap(row)) return h('div', { class: 'dl' }, h('span', { class: 'half' }, half(row.l, 'old')), h('span', { class: 'half' }, half(row.r, 'new')));
    if (row[0] === '\\') return h('div', { class: 'dl nonl' }, row[3]);
    return h('div', { class: 'dl' }, half(row, 'both'));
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
    const rows = env.options.split ? splitRows(s.items) : s.items;
    inner.replaceChildren();
    for (let i = 0; i < rows.length; i += CHUNK) {
      const chunk = h('div', { class: 'dchunk', style: `height:${Math.min(CHUNK, rows.length - i) * LINE_PX}px` });
      chunk.fill = () => rows.slice(i, i + CHUNK).map(rowEl);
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
 * response of `/api/discussion`; its inline threads show as buttons on their lines.
 */
export function renderDiff(data, row, discussion) {
  const options = Object.fromEntries(Object.entries(OPTIONS).map(([k, [key, def]]) => [k, (localStorage.getItem(key) ?? def) === '1']));
  const scroller = h('div', { class: 'dscroll' });
  // A chunk gets its rows near the view and loses them away from it. It keeps its height.
  const observer = new IntersectionObserver((entries) => {
    for (const { target: chunk, isIntersecting } of entries) {
      if (isIntersecting && !chunk.firstChild) {
        chunk.append(...chunk.fill());
        chunk.style.height = '';
      } else if (!isIntersecting && chunk.firstChild && chunk.offsetHeight) {
        chunk.style.height = `${chunk.offsetHeight}px`;
        chunk.replaceChildren();
      }
    }
  }, { root: scroller, rootMargin: '1500px 0px' });

  const pop = h('div', { class: 'tpop', popover: 'auto' });
  /** Shows the threads in a box over the code, below the button or above it. */
  const open = (anchor, threads) => {
    pop.replaceChildren(...threads.map((t) => threadCard(t, Date.now())));
    pop.showPopover();
    open.anchor = anchor;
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
  scroller.addEventListener('scroll', () => pop.matches(':popover-open') && pop.hidePopover());

  const env = { options, observer, open, row, head: data.head };
  const sections = data.files.map((f) => fileSection(f, env));
  scroller.append(...sections.map((s) => s.el));
  discussion.then((d) => {
    const byPath = Map.groupBy(d.items.filter((i) => i.kind === 'thread'), (t) => t.path);
    for (const s of sections) if (byPath.has(s.file.path)) s.setThreads(byPath.get(s.file.path));
  }, () => {});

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
  return [bar, tree, sections.length ? scroller : h('p', { class: 'muted pad' }, 'The PR changes no file.'), pop];
}
