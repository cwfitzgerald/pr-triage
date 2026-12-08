// The diff tab: filters by file class, the tree of changed files, and the diff of each file.

import { h } from './dom.js';
import { fileTree } from './model.js';

const CLASSES = [['source', 'Source'], ['generated', 'Generated'], ['test', 'Test']];
/** Height estimate of one diff line, for a file that is not rendered yet. */
const LINE_PX = 20;
/** A file with more diff lines than this starts collapsed. */
const LARGE = 3000;

const counts = (add, del) => h('span', { class: 'pm' }, add > 0 && h('span', { class: 'add' }, `+${add}`), del > 0 && h('span', { class: 'del' }, `−${del}`));

function codeCell(text) {
  const td = h('td', { class: 'code' });
  if (typeof text === 'string') td.textContent = text;
  else for (const [cls, t] of text) td.append(cls ? h('span', { class: `s-${cls}` }, t) : t);
  return td;
}

function diffTable(file) {
  const tbody = h('tbody');
  for (const hunk of file.hunks) {
    tbody.append(h('tr', { class: 'hunk' }, h('td', { colspan: 3 }, hunk.header)));
    for (const [kind, old, neu, text] of hunk.lines) {
      if (kind === '\\') tbody.append(h('tr', { class: 'nonl' }, h('td', { colspan: 3 }, text)));
      else tbody.append(h('tr', { class: kind === '+' ? 'add' : kind === '-' ? 'del' : null }, h('td', { class: 'ln' }, old ?? ''), h('td', { class: 'ln' }, neu ?? ''), codeCell(text)));
    }
  }
  return h('table', { class: 'dtable' }, tbody);
}

/** One file of the diff as `{file, el, add, del, show}`. The lines render when the file comes near the view. */
function fileSection(file, observer) {
  const lines = file.hunks.flatMap((k) => k.lines);
  const add = lines.filter((l) => l[0] === '+').length;
  const del = lines.filter((l) => l[0] === '-').length;
  const note = file.binary ? 'Binary file.' : !file.hunks.length ? 'No change of content.' : null;
  const body = note ? h('div', { class: 'dbody muted pad' }, note) : h('div', { class: 'dbody', style: `min-height:${(lines.length + file.hunks.length) * LINE_PX}px` });
  body.render = () => {
    if (note || body.firstChild) return;
    body.style.minHeight = '';
    body.append(diffTable(file));
  };
  const toggle = h('button', { class: 'caret', title: 'Show or hide the file', onclick: () => show(body.hidden) });
  const el = h('section', { class: 'dfile' },
    h('div', { class: 'dhead' }, toggle,
      h('span', { class: 'dpath' }, file.old_path && `${file.old_path} → `, file.path),
      file.status !== 'modified' && h('span', { class: `chip fs-${file.status}` }, file.status),
      file.class !== 'source' && h('span', { class: 'chip' }, file.class),
      lines.length > LARGE && h('span', { class: 'muted' }, `${lines.length} lines`),
      h('span', { class: 'spacer' }), counts(add, del)),
    body);
  function show(on) {
    body.hidden = !on;
    toggle.setAttribute('aria-expanded', String(on));
  }
  show(lines.length <= LARGE);
  observer.observe(body);
  return { file, el, add, del, show };
}

function treeList(node, onPick) {
  return h('ul', null,
    node.dirs.map((d) => h('li', null, h('details', { open: true }, h('summary', null, d.name), treeList(d, onPick)))),
    node.files.map(({ name, file: s }) => h('li', null, h('button', { class: `tfile fs-${s.file.status}`, title: s.file.path, onclick: () => onPick(s) },
      h('span', { class: 'tname' }, name), counts(s.add, s.del)))));
}

/** The nodes of the diff tab for the response of `/api/diff`. */
export function renderDiff(data) {
  const scroller = h('div', { class: 'dscroll' });
  const observer = new IntersectionObserver((entries) => {
    for (const e of entries) {
      if (!e.isIntersecting) continue;
      e.target.render();
      observer.unobserve(e.target);
    }
  }, { root: scroller, rootMargin: '1000px 0px' });
  const sections = data.files.map((f) => fileSection(f, observer));
  scroller.append(...sections.map((s) => s.el));

  const selected = new Set();
  const tree = h('nav', { class: 'dtree' });
  const total = h('span', { class: 'muted' });
  const pick = (s) => {
    s.show(true);
    s.el.scrollIntoView({ block: 'start' });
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
  const bar = h('div', { class: 'dbar' }, chips, total, h('span', { class: 'spacer' }),
    h('code', { class: 'muted', title: `Merge base ${data.merge_base}\nHead ${data.head}` }, data.head.slice(0, 7)));
  return [bar, tree, sections.length ? scroller : h('p', { class: 'muted pad' }, 'The PR changes no file.')];
}
