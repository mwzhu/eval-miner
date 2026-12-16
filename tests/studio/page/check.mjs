// Checks for the studio pages, run on the real studio-kit.js, stream.js and app.js with a small stand-in for the
// browser.
//
//   node tests/studio/page/check.mjs [--static DIR]
//
// It exits with 1 when a check fails. `--static` points it at another copy of the page files.

import { readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '../../..');
const flag = process.argv.indexOf('--static');
const pages = flag === -1 ? join(root, 'src/evalminer/workbench/static') : resolve(process.argv[flag + 1]);

// ---- a stand-in browser: elements that remember what they were given, a clock and a network the checks drive.
//
// An element knows its parent, and its page knows which element has the focus. As in a browser, an element
// that leaves the page loses the focus and hears a blur, an element that is off or not on the page cannot
// take the focus, and a click on a button that is off does nothing. Nothing is laid out: an element has the
// `offsetTop` and `offsetHeight` a check gives it, and none otherwise.

const TYPED = new Set(['textarea', 'input']);

class Node {
  constructor(tag, page = null) {
    Object.assign(this, { tag, page, attrs: {}, children: [], listeners: {}, parentNode: null, className: '', value: TYPED.has(tag) ? '' : undefined, hidden: false, style: { setProperty() {} } });
  }
  setAttribute(name, value) {
    this.attrs[name] = value;
  }
  addEventListener(name, listener) {
    this.listeners[name] = listener;
  }
  append(...children) {
    for (const child of children) {
      if (child instanceof Node) {
        child.leave();
        child.parentNode = this;
      }
      this.children.push(child);
    }
  }
  replaceChildren(...children) {
    for (const child of [...this.children]) if (child instanceof Node) child.leave();
    this.children = [];
    this.append(...children);
  }
  insertBefore(child, before) {
    child.leave();
    child.parentNode = this;
    this.children.splice(this.children.indexOf(before), 0, child);
    return child;
  }
  remove() {
    this.leave();
  }
  leave() {
    const parent = this.parentNode;
    if (!parent) return;
    parent.children.splice(parent.children.indexOf(this), 1);
    this.parentNode = null;
    const active = this.page?.active;
    if (!active || !this.contains(active)) return;
    this.page.active = null;
    active.fire('blur');
  }
  contains(node) {
    for (let at = node; at; at = at.parentNode) if (at === this) return true;
    return false;
  }
  get childNodes() {
    return this.children;
  }
  get firstChild() {
    return this.children[0] ?? null;
  }
  get id() {
    return this.attrs.id;
  }
  get dataset() {
    return Object.fromEntries(Object.entries(this.attrs).filter(([name]) => name.startsWith('data-')).map(([name, value]) => [name.slice(5), value]));
  }
  get disabled() {
    return 'disabled' in this.attrs;
  }
  set disabled(off) {
    if (!off) delete this.attrs.disabled;
    else this.attrs.disabled = '';
    if (off && this.page?.active === this) this.page.active = null;
  }
  get textContent() {
    return this.children.map((child) => (typeof child === 'string' ? child : child.textContent)).join('');
  }
  set textContent(words) {
    this.replaceChildren(...(words ? [words] : []));
  }
  get innerHTML() {
    return this.children.map(html).join('');
  }
  // One or more of: a tag, .class names, and [name] or [name="value"], in that order and each optional, with
  // commas between them.
  matches(selector) {
    return selector.split(',').some((one) => {
      const read = /^([\w-]*)((?:\.[\w-]+)*)(?:\[([\w-]+)(?:="([^"]*)")?\])?$/.exec(one.trim());
      if (!read) throw new Error(`the stand-in browser cannot read the selector ${one}`);
      const [, tag, classes, name, value] = read;
      const named = this.className.split(' ');
      if (!classes.split('.').filter(Boolean).every((wanted) => named.includes(wanted))) return false;
      return (!tag || tag === this.tag) && (!name || (name in this.attrs && (value === undefined || String(this.attrs[name]) === value)));
    });
  }
  querySelectorAll(selector) {
    return within(this).filter((one) => one.matches(selector));
  }
  querySelector(selector) {
    return this.querySelectorAll(selector)[0] ?? null;
  }
  closest(selector) {
    for (let at = this; at; at = at.parentNode) if (at.matches(selector)) return at;
    return null;
  }
  focus() {
    const { page } = this;
    if (!page || this.disabled || !page.body.contains(this) || page.active === this) return;
    const before = page.active;
    page.active = null;
    before?.fire('blur');
    if (page.body.contains(this)) page.active = this;
  }
  blur() {
    if (this.page?.active !== this) return;
    this.page.active = null;
    this.fire('blur');
  }
  setSelectionRange(start, end) {
    Object.assign(this, { selectionStart: start, selectionEnd: end });
  }
  // What the page scrolled, in order: an element that was asked into view, and a pane that was set to a place.
  scrollIntoView(how) {
    this.page?.scrolls.push({ el: this, how });
  }
  get scrollTop() {
    return this.top ?? 0;
  }
  set scrollTop(top) {
    this.top = top;
    this.page?.scrolls.push({ el: this, top });
  }
  // What a listener is told. A check reads `defaultPrevented` off what comes back.
  fire(name, event = {}) {
    const told = { target: this, key: '', defaultPrevented: false, ...event, preventDefault: () => (told.defaultPrevented = true) };
    this.listeners[name]?.(told);
    return told;
  }
  click() {
    if (!this.disabled) this.fire('click');
  }
  // The expert types at the caret, or at the end when the caret was never set.
  type(words) {
    const [start, end] = [this.selectionStart ?? this.value.length, this.selectionEnd ?? this.value.length];
    this.value = this.value.slice(0, start) + words + this.value.slice(end);
    this.setSelectionRange(start + words.length, start + words.length);
    this.fire('input');
  }
}

const html = (node) =>
  typeof node === 'string'
    ? node
    : `<${node.tag}${node.className ? ` class="${node.className}"` : ''}${Object.entries(node.attrs).map(([name, value]) => ` ${name}="${value}"`).join('')}>${node.innerHTML}</${node.tag}>`;

const text = (node) => (typeof node === 'string' ? node : node.children.map(text).join(' '));
const all = (node, tag) => (typeof node === 'string' ? [] : [...(node.tag === tag ? [node] : []), ...node.children.flatMap((child) => all(child, tag))]);
const within = (node) => node.children.filter((child) => child instanceof Node).flatMap((child) => [child, ...within(child)]);
const classed = (node, name) => within(node).filter((one) => one.className.split(' ').includes(name));
const source = (name) => readFileSync(join(pages, name), 'utf8');

// One page: a body, the element that has the focus, a clock and a store. `document` is what a page file sees.
// A page that is handed the store of another one is that page after a reload. `waits` is how long each timer
// was asked to wait, in the order the timers were set.
function page(store = new Map()) {
  const self = { active: null, timers: new Map(), waits: [], store, heard: {}, window: {}, scrolls: [] };
  let nextTimer = 0;
  self.body = new Node('body', self);
  self.document = {
    body: self.body,
    title: '',
    documentElement: { style: { setProperty() {} } },
    createElement: (tag) => new Node(tag, self),
    getElementById: (id) => self.body.querySelectorAll('[id]').find((one) => one.id === id) ?? null,
    querySelectorAll: (selector) => self.body.querySelectorAll(selector),
    addEventListener: (name, listener) => (self.heard[name] = listener),
    // As in a browser: an element that left the page does not hold the focus.
    get activeElement() {
      return self.active && self.body.contains(self.active) ? self.active : self.body;
    },
  };
  self.globals = {
    Node,
    Element: Node,
    document: self.document,
    console,
    localStorage: { getItem: (key) => self.store.get(key) ?? null, setItem: (key, value) => self.store.set(key, String(value)) },
    setTimeout: (work, wait) => (self.timers.set(++nextTimer, work), self.waits.push(wait), nextTimer),
    clearTimeout: (id) => self.timers.delete(id),
    // What the window is asked to tell the page about, such as a new size.
    addEventListener: (name, listener) => (self.window[name] = listener),
  };
  // The clock moves on: every timer that waits runs once.
  self.tick = async () => {
    const due = [...self.timers.values()];
    self.timers.clear();
    due.forEach((work) => work());
    await settle();
  };
  return self;
}

function browser() {
  const timers = new Map();
  const calls = [];
  let nextTimer = 0;
  const context = vm.createContext({
    Node,
    document: { createElement: (tag) => new Node(tag) },
    crypto: globalThis.crypto,
    setTimeout: (work) => (timers.set(++nextTimer, work), nextTimer),
    clearTimeout: (id) => timers.delete(id),
    fetch: (path, init) => new Promise((answer, fail) => calls.push({ method: init.method, path, body: init.body, answer, fail })),
  });
  vm.runInContext(`${source('studio-kit.js')}\n;globalThis.StudioKit = StudioKit;`, context, { filename: 'studio-kit.js' });
  const reply = (call, status, data) => call.answer({ ok: status < 300, status, text: async () => JSON.stringify(data), json: async () => data });
  return {
    kit: context.StudioKit,
    calls,
    timers,
    ok: (call, data) => reply(call, 200, data),
    refuse: (call, status, data) => reply(call, status, data),
    // The clock moves on: every timer that waits runs once.
    async tick() {
      const due = [...timers.values()];
      timers.clear();
      due.forEach((work) => work());
      await settle();
    },
  };
}

const settle = () => new Promise((done) => setImmediate(done));

async function outcome(promise) {
  try {
    return { value: await promise };
  } catch (error) {
    return { error };
  }
}

// ---- the checks

let failed = 0;
const checks = [];
const check = (name, work) => checks.push([name, work]);

function same(got, want, what) {
  const [a, b] = [JSON.stringify(got), JSON.stringify(want)];
  if (a !== b) throw new Error(`${what}: got ${a?.slice(0, 300)}, expected ${b}`);
}

const idle = { job: null };
const running = { job: { state: 'running' } };

check('after leaving an eval set, an upload that was on its way changes nothing and nothing more is sent', async () => {
  const b = browser();
  const seen = [];
  const visit = b.kit.visit('/p/a', { onView: (view) => seen.push(view) });
  const upload = outcome(visit.upload({ role: 'set', name: 'a.csv', text: 'question,answer' }));
  await settle();
  visit.leave();
  b.ok(b.calls[0], { files: ['a.csv'], job: null });
  same((await upload).error instanceof b.kit.Gone, true, 'the upload ends as gone');
  same(seen, [], 'views handed to the page');
  same((await outcome(visit.plan({ task: 'x' }))).error instanceof b.kit.Gone, true, 'a later save ends as gone');
  same((await outcome(visit.start({ id: 'j', kind: 'plan' }))).error instanceof b.kit.Gone, true, 'a later job ends as gone');
  same(b.calls.map((call) => `${call.method} ${call.path}`), ['POST /p/a/api/studio/files'], 'requests sent');
});

check('a file still being read when the person leaves is never posted', async () => {
  const b = browser();
  const visit = b.kit.visit('/p/a');
  let finishRead;
  const read = outcome(visit.wait(new Promise((done) => (finishRead = done))).then((text) => visit.upload({ role: 'set', name: 'a.csv', text })));
  visit.leave();
  finishRead('question,answer');
  same((await read).error instanceof b.kit.Gone, true, 'the action ends as gone');
  same(b.calls.length, 0, 'requests sent');
});

check('a failure that arrives after leaving is not reported', async () => {
  const b = browser();
  const visit = b.kit.visit('/p/a');
  const upload = outcome(visit.upload({}));
  await settle();
  visit.leave();
  b.refuse(b.calls[0], 422, { say: 'An eval set must be a .csv, .json or .jsonl file.' });
  same((await upload).error instanceof b.kit.Gone, true, 'the upload ends as gone');
});

check('a new eval set becomes the place the visit writes to', async () => {
  const b = browser();
  const visit = b.kit.visit(null);
  const made = visit.create({ sentence: 'Questions about chess.' });
  await settle();
  b.ok(b.calls[0], { id: 'chess 1/2' });
  same((await made).id, 'chess 1/2', 'the card');
  visit.upload({ role: 'set', name: 'a.csv', text: '' });
  await settle();
  same(b.calls.map((call) => `${call.method} ${call.path}`), ['POST /api/projects', 'POST /p/chess%201%2F2/api/studio/files'], 'requests sent');
});

check('an older read that arrives after a job started is dropped, and the page goes on asking', async () => {
  const b = browser();
  const seen = [];
  const visit = b.kit.visit('/p/a', { onView: (view) => seen.push(view) });
  const read = visit.view();
  const start = visit.start({ id: 'j1', kind: 'revise' });
  await settle();
  b.ok(b.calls[1], running);
  await start;
  b.ok(b.calls[0], idle);
  same(await read, null, 'the old read');
  same(seen, [running], 'views handed to the page');
  same(b.timers.size, 1, 'a next read is planned');
  await b.tick();
  same(`${b.calls[2].method} ${b.calls[2].path}`, 'GET /p/a/api/studio', 'the next read');
});

check('reads are taken newest last', async () => {
  const b = browser();
  const seen = [];
  const visit = b.kit.visit('/p/a', { onView: (view) => seen.push(view.n) });
  const [first, second] = [visit.view(), visit.view()];
  await settle();
  b.ok(b.calls[1], { n: 2, job: null });
  b.ok(b.calls[0], { n: 1, job: null });
  same([await first, (await second).n], [null, 2], 'what each read gave');
  same(seen, [2], 'views handed to the page');
  await settle();
  same(b.calls.length, 2, 'the read that was dropped is followed by no other read: the newer read is on the page');
});

check('of two writes the page keeps the view of the later one, and each gets its own answer', async () => {
  const b = browser();
  const seen = [];
  const visit = b.kit.visit('/p/a', { onView: (view) => seen.push(view.n) });
  const [first, second] = [visit.offer({ job: 'j', parts: ['a'] }), visit.offer({ job: 'j', parts: ['a', 'b'] })];
  await settle();
  b.ok(b.calls[1], { n: 2, job: null });
  b.ok(b.calls[0], { n: 1, job: null });
  same([(await first).n, (await second).n], [1, 2], 'what each write gave');
  same(seen, [2], 'views handed to the page');
});

check('the page asks again while a job runs, through an error, and stops when the job ends', async () => {
  const b = browser();
  const said = [];
  const seen = [];
  const visit = b.kit.visit('/p/a', { onView: (view) => seen.push(view.job?.state ?? 'none'), onError: (message) => said.push(message) });
  const start = visit.start({ id: 'j1', kind: 'plan' });
  await settle();
  b.ok(b.calls[0], running);
  await start;
  await b.tick();
  b.calls[1].fail(new TypeError('network'));
  await settle();
  same(said, ['The app did not answer. Check that it is still running, then try again.'], 'what the person is told');
  await b.tick();
  b.ok(b.calls[2], { job: { state: 'ready' } });
  await settle();
  same(seen, ['running', 'ready'], 'views handed to the page');
  same(b.timers.size, 0, 'reads planned after the job ended');
});

check('a write whose answer comes after a newer read does not replace it, and the page reads again', async () => {
  const b = browser();
  const seen = [];
  const visit = b.kit.visit('/p/a', { onView: (view) => seen.push(view.n) });
  const write = visit.cancel('j1');
  await settle();
  const read = visit.view();
  await settle();
  b.ok(b.calls[1], { n: 2, job: { state: 'running' } });
  await read;
  same([seen, b.timers.size], [[2], 1], 'the read that was sent later is shown, and the page asks again while its job runs');
  b.ok(b.calls[0], { n: 1, job: null });
  same((await write).n, 1, 'the write gets its own answer');
  await settle();
  same(seen, [2], 'the older answer of the write is not shown');
  same(b.calls.slice(2).map((call) => `${call.method} ${call.path}`), ['GET /p/a/api/studio'], 'the page reads again at once, because neither answer is known to be the newest');
  b.ok(b.calls[2], { n: 3, job: { state: 'running' } });
  await settle();
  same([seen, b.timers.size], [[2, 3], 1], 'the fresh view is shown, and the page still asks while the job runs');
});

check('a read that was sent after a write and answered after it is not shown, and the page reads once more', async () => {
  const b = browser();
  const seen = [];
  const visit = b.kit.visit('/p/a', { onView: (view) => seen.push(view.n) });
  const sent = () => b.calls.map((call) => `${call.method} ${call.path}`);
  const write = visit.cancel('j1');
  await settle();
  const read = visit.view();
  await settle();
  // The write is answered first. Its view can be from before the read was answered by the server.
  b.ok(b.calls[0], { n: 1, job: null });
  same((await write).n, 1, 'the write gets its own answer');
  same([seen, b.timers.size, b.calls.length], [[1], 0, 2], 'the view of the write is shown, and with no job running nothing more is planned');
  b.ok(b.calls[1], { n: 2, job: null });
  same(await read, null, 'the read is not shown: the write counted as the newer one');
  await settle();
  same(sent().slice(2), ['GET /p/a/api/studio'], 'the page reads once more, because the read that was dropped can have been the newer of the two');
  b.ok(b.calls[2], { n: 3, job: null });
  await settle();
  same([seen, b.calls.length, b.timers.size], [[1, 3], 3, 0], 'the fresh view is shown, and nothing more is asked');

  // Two reads that one write overtook are followed by one read, not by two.
  const c = browser();
  const shown = [];
  const other = c.kit.visit('/p/a', { onView: (view) => shown.push(view.n) });
  const [w, r1, r2] = [other.cancel('j1'), other.view(), other.view()];
  await settle();
  c.ok(c.calls[0], { n: 1, job: null });
  await w;
  c.ok(c.calls[1], { n: 2, job: null });
  c.ok(c.calls[2], { n: 3, job: null });
  same([await r1, await r2], [null, null], 'both reads are dropped');
  await settle();
  same(c.calls.length, 4, 'one read follows them');
  c.ok(c.calls[3], { n: 4, job: null });
  await settle();
  same([shown, c.calls.length], [[1, 4], 4], 'and its view is shown');
});

check('a page that asks again itself after a read that failed is not asked for a second time by the visit', async () => {
  const b = browser();
  const said = [];
  const visit = b.kit.visit('/p/a', { onError: (message) => (said.push(message), true) });
  const start = visit.start({ id: 'j1', kind: 'plan' });
  await settle();
  b.ok(b.calls[0], running);
  await start;
  await b.tick();
  b.calls[1].fail(new TypeError('network'));
  await settle();
  same([said.length, b.timers.size], [1, 0], 'the page is told once, and the visit plans no read of its own');
});

check("the server's sentence on a refusal is what the action gets", async () => {
  const b = browser();
  const visit = b.kit.visit('/p/a');
  const plan = outcome(visit.plan({}));
  await settle();
  b.refuse(b.calls[0], 409, { say: 'A proposed version waits for you. Apply it or discard it first.' });
  same((await plan).error.message, 'A proposed version waits for you. Apply it or discard it first.', 'the message');
});

check('a set over 5 MB and material over 1 MB are refused before they are read', async () => {
  const { kit } = browser();
  same(kit.fileProblem({ name: 'big.csv', size: 15_000_000 }, 'set'), 'big.csv is over 5 MB. Split it into smaller files.', '15 MB set');
  same(kit.fileProblem({ name: 'ok.csv', size: 4_999_999 }, 'set'), '', 'set under the limit');
  same(
    kit.fileProblem({ name: 'notes.txt', size: 1_200_000 }, 'material'),
    'notes.txt is over 1 MB. The material of one eval set can hold 1 MB of text in total. Send a shorter file.',
    '1.2 MB material',
  );
  same(kit.fileProblem({ name: 'notes.txt', size: 900_000 }, 'material'), '', 'material under the limit');
  same(kit.fileProblem({ name: 'rules.pdf', size: 10 }, 'material').startsWith('rules.pdf is a PDF.'), true, 'a PDF');
});

check('a file with 150,000 columns is shown, and says how many columns are left out', async () => {
  const { kit } = browser();
  const columns = Array.from({ length: 150_000 }, (_, n) => ({ name: `c${n}`, role: n === 149_999 ? 'input' : 'ignore', sample: ['x'] }));
  const table = kit.columnsTable({ id: 's1', name: 'wide.csv', columns }, () => {});
  const rows = all(table, 'tr').slice(1);
  same(rows.length, 40, 'columns shown');
  same(text(rows[0].children[0]), 'c149999', 'the column that holds the question comes first');
  same(text(all(table, 'p')[0]), '149960 more columns are not shown. To change one of them, keep fewer columns in the file.', 'the line under the table');
});

check('each column lists its own first values, so a value is never shown beside another row’s', async () => {
  const { kit } = browser();
  const columns = [
    { name: 'question', role: 'input', sample: ['first q', 'second q'] },
    { name: 'answer', role: 'answer', sample: ['answer of row two'] },
    { name: 'constructor', role: 'tag', sample: [] },
  ];
  const table = kit.columnsTable({ id: 's1', name: 'a.csv', columns }, null);
  same(all(table, 'tr').map((row) => row.children.map(text)), [
    ['Column', 'Used as', 'Its first values'],
    ['question', 'What is asked The answer Grading points A title A tag Not used', 'first q second q'],
    ['answer', 'What is asked The answer Grading points A title A tag Not used', 'answer of row two'],
    ['constructor', 'What is asked The answer Grading points A title A tag Not used', 'Empty'],
  ], 'the rows');
  same(all(table, 'select').map((select) => select.value), ['input', 'answer', 'tag'], 'what each column is used as');
});

check('a second column chosen as the answer takes that use from the first', async () => {
  const { kit } = browser();
  const columns = [
    { name: 'question', role: 'input' },
    { name: 'expected', role: 'answer' },
    { name: '__proto__', role: 'tag' },
    { name: 'constructor', role: 'ignore' },
  ];
  const picked = kit.remapped(columns, 'constructor', 'answer');
  same(JSON.stringify(picked.mapping), '{"question":"input","expected":"ignore","__proto__":"tag","constructor":"answer"}', 'the uses sent');
  same(picked.displaced, ['expected'], 'the columns that gave up the use');
  same(kit.remapped(columns, 'constructor', 'tag').displaced, [], 'a tag displaces nothing');
});

check('two columns that both hold the answer are named, with the one that is read', async () => {
  const { kit } = browser();
  const columns = [{ name: 'q', role: 'input' }, { name: 'a', role: 'answer' }, { name: 'b', role: 'answer' }, { name: 't', role: 'tag' }, { name: 'u', role: 'tag' }];
  same(kit.roleClashes(columns), ['2 columns are used as the answer: a, b. Only b is read. Set the others to “Not used” or to a tag.'], 'the warnings');
  same(kit.roleClashes(columns.filter((column) => column.name !== 'b')), [], 'no clash');
});

check('tag counts use the corrected value of an example', async () => {
  const { kit } = browser();
  const row = (facets, edits = {}) => ({ facets, outcome: { decision: 'in', edits } });
  const rows = [
    row({ difficulty: 'easy', constructor: 'alpha' }),
    row({ difficulty: 'easy', constructor: 'beta' }, { difficulty: 'hard' }),
    row({ difficulty: 'hard', constructor: 'beta' }, { constructor: 'alpha' }),
    row({ constructor: 'alpha' }),
  ];
  same(kit.tagTotals(rows, ['difficulty', 'constructor']), { difficulty: { easy: 1, hard: 2, unset: 1 }, constructor: { alpha: 3, beta: 1 } }, 'the counts');
  same(kit.tagTotals(rows, ['toString']), { toString: { unset: 4 } }, 'a tag no example carries');
});

check('what the server sends is read without inherited names', async () => {
  const { kit } = browser();
  const sent = kit.parse('{"facets": {"constructor": "alpha", "__proto__": "x"}, "list": [{"toString": 1}]}');
  same(['toString' in sent.facets, 'hasOwnProperty' in sent, sent.facets.constructor, sent.facets.__proto__, 'valueOf' in sent.list[0]], [false, false, 'alpha', 'x', false], 'lookups');
  const words = kit.table({ origin: 'source' });
  same([words.origin, words.constructor, words.toString, 'constructor' in words], ['source', undefined, undefined, false], 'a table of words');
  same(kit.own({ a: 1 }, 'constructor'), undefined, 'a value an object does not own');
});

check('the tags a rewrite changed are named', async () => {
  const { kit } = browser();
  same(kit.tagChanges({ difficulty: 'easy', area: 'salary cap' }, { difficulty: 'hard', area: 'salary cap' }), [{ name: 'difficulty', was: 'easy', now: 'hard' }], 'one changed');
  same(kit.tagChanges({ area: 'salary cap' }, { area: 'salary cap', constructor: 'beta' }), [{ name: 'constructor', was: null, now: 'beta' }], 'one added');
  same(kit.tagChanges({ area: 'salary cap' }, { area: 'salary cap' }), [], 'none');
});

check('a reason whose tag was corrected gives the corrected value', async () => {
  const { kit } = browser();
  const chip = { term: { facet: 'difficulty', values: ['easy'] }, say: 'difficulty is easy' };
  same(kit.correctedTo(chip, { difficulty: 'hard' }, {}), 'hard', 'a saved correction');
  same(kit.correctedTo(chip, { difficulty: 'easy' }, { difficulty: 'medium' }), 'medium', 'a correction picked and not saved');
  same(kit.correctedTo(chip, { difficulty: 'easy' }, {}), null, 'no correction');
  same(kit.correctedTo({ term: { facet: 'constructor', values: ['alpha'] } }, {}, {}), null, 'a tag with no box');
});

// The sentences of a proposal live in app.js, which runs only in a browser. This takes those functions out of
// the real file and runs them as the eval set page (studio) or as the mined-run page.
function proposalPage(studio) {
  const page = source('app.js');
  const line = (start) => page.split('\n').find((one) => one.startsWith(start));
  const between = (start, end) => {
    const [from, to] = [page.indexOf(start), page.indexOf(end)];
    if (from < 0 || to < from) throw new Error(`the proposal sentences moved in app.js: ${start}`);
    return page.slice(from, to);
  };
  if (!line('const count =') || !line('const either =')) throw new Error('the proposal sentences moved in app.js');
  // The row of one judgement is drawn with page pieces that need a browser. Each stand-in says only which piece it is.
  const piece = (name) => () => `[${name}]`;
  const context = vm.createContext({
    STUDIO: studio,
    h: (tag, attrs, ...children) => ({ tag, children: children.flat(Infinity).filter((child) => child !== null && child !== undefined) }),
    opener: piece('opener'), outcomeBadge: piece('outcome'), rowContext: piece('context'), judgementWords: piece('judgement'),
    diffChanges: piece('changes'),
  });
  vm.runInContext(
    [line('const count ='), line('const either ='), between('function emptiedWords(', '// The same facts for a proposal'),
      between('function exceptionRow(', 'const flipRow ='), between('function diffView(', '// A change the workbench suggested'),
      'globalThis.facts = proposalFacts; globalThis.row = exceptionRow; globalThis.diff = diffView;'].join('\n'),
    context,
  );
  return context;
}

function proposalFacts(studio) {
  const { facts } = proposalPage(studio);
  return (proposal) => facts(proposal).slice(0, 2).concat(facts(proposal)[3]);
}

const KEPT = { row: { key: 'case:kept' }, stands: false };

check('an eval set proposal counts a kept example that it empties among the examples that leave', async () => {
  const facts = proposalFacts(true);
  same(facts({ flips: 16, cases_emptied: 5, kept_emptied: 1, confirms: 0, exceptions: [KEPT] }), [
    'Changes 11 examples you have not judged', '6 examples leave the set',
    '1 earlier judgement disagrees. 1 kept example ends with no answer and is not in the set',
  ], 'a rule that empties a kept example');
  same(facts({ flips: 4, cases_emptied: 0, kept_emptied: 1, confirms: 0, exceptions: [KEPT, { row: { key: 'case:out-before' }, stands: false }] }), [
    'Changes 4 examples you have not judged', '1 example leaves the set',
    '2 earlier judgements disagree. 2 kept examples end with no answer and are not in the set',
  ], 'one kept example leaves now and one was out before');
  same(facts({ flips: 21, cases_emptied: 0, kept_emptied: 0, cases_returned: 7, confirms: 0, exceptions: [] }).slice(0, 2), [
    'Changes 14 examples you have not judged', 'No example leaves the set'], 'a retired lesson brings seven examples back');
  same(facts({ flips: 21, cases_emptied: 7, kept_emptied: 1, confirms: 0, exceptions: [] }), [
    'Changes 14 examples you have not judged', '8 examples leave the set', 'No earlier judgement disagrees',
  ], 'a way out that revises the judgement on the kept example');
  same(facts({ flips: 0, cases_emptied: 0, kept_emptied: 1, confirms: 0, exceptions: [KEPT] }).slice(0, 2), [
    'Changes 0 examples you have not judged', '1 example leaves the set'], 'only the kept example leaves');
  same(facts({ flips: 3, cases_emptied: 1, confirms: 0, exceptions: [] }).slice(0, 2), [
    'Changes 2 examples you have not judged', '1 example leaves the set'], 'a server that sends no count of kept examples');
});

check('a mined run proposal counts a kept example that it empties among the examples that leave', async () => {
  const facts = proposalFacts(false);
  same(facts({ flips: 16, cases_emptied: 5, kept_emptied: 1, confirms: 0, exceptions: [KEPT] }), [
    'Changes 16 items you have not judged', '6 examples become empty and leave the set',
    '1 earlier judgement disagrees. 1 kept example ends with no claim and is not in the set',
  ], 'a rule that empties a kept example');
  same(facts({ flips: 0, cases_emptied: 0, kept_emptied: 1, confirms: 0, exceptions: [KEPT] })[1],
    '1 example becomes empty and leaves the set', 'only the kept example leaves');
  same(facts({ flips: 3, cases_emptied: 1, kept_emptied: 0, confirms: 0, exceptions: [] })[1],
    '1 of them is an example that becomes empty and leaves the set', 'no kept example leaves');
  same(facts({ flips: 2, cases_emptied: 2, confirms: 0, exceptions: [] })[1],
    'They are examples that become empty and leave the set', 'every changed item is an example that leaves');
});

const STANDS = { row: { key: 'case:judged' }, stands: true };
const disagree = (studio, exceptions) => proposalFacts(studio)({ flips: 3, cases_emptied: 0, confirms: 0, exceptions })[2];

check('an example that two rules meet is one judgement, and it is the kept example that ends out of the set', async () => {
  same(disagree(true, [STANDS, { ...STANDS }]), '1 earlier judgement disagrees and stays as judged', 'the same judgement under two lessons');
  same(disagree(true, [STANDS, KEPT]), '2 earlier judgements disagree. 1 kept example ends with no answer and is not in the set',
    'one judgement stays as judged and one kept example ends with no answer');
  const both = [{ row: { key: 'case:kept' }, stands: true }, KEPT];
  same(disagree(true, both), '1 earlier judgement disagrees. 1 kept example ends with no answer and is not in the set',
    'one lesson only disagrees and a later one empties the example');
  same(disagree(true, [...both].reverse()), '1 earlier judgement disagrees. 1 kept example ends with no answer and is not in the set',
    'one lesson empties the example and a later one only disagrees');
  same(disagree(false, both), '1 earlier judgement disagrees. 1 kept example ends with no claim and is not in the set', 'on a mined run');
  same(disagree(true, [KEPT, { ...KEPT }]), '1 earlier judgement disagrees. 1 kept example ends with no answer and is not in the set',
    'two lessons empty the same kept example');
  same(disagree(false, [KEPT, { ...KEPT }]), '1 earlier judgement disagrees. 1 kept example ends with no claim and is not in the set',
    'two rules empty the same kept example, on a mined run');
  same(disagree(false, [STANDS, { ...STANDS }]), '1 earlier judgement disagrees and stays as judged', 'the same judgement under two rules, on a mined run');
});

check('the row of a keep on an example says that it does not hold against a lesson on its answer', async () => {
  const kept = { ...KEPT, row: { key: 'case:kept', card: 'case:kept', heading: 'A kept example' }, judged: {}, reviewer: 'dana' };
  same(text(proposalPage(true).row(kept)), [
    '[opener] [outcome] [judgement]',
    'This keep is on the example, and the lesson is about its answer. A keep on an example does not keep its answer. To hold the answer against a lesson, keep the answer itself.',
  ].join(' '), 'an eval set');
  same(text(proposalPage(false).row(kept)), [
    '[opener] [outcome] [judgement]',
    'This keep is on the example, and the rule is about its claims. A keep on an example does not keep its claims. To hold a claim against a rule, keep the claim itself.',
  ].join(' '), 'a mined run');
  same(text(proposalPage(true).row({ ...kept, stands: true })), '[opener] [outcome] [judgement]', 'a judgement that holds, on an eval set');
  same(text(proposalPage(false).row({ ...kept, stands: true })), '[opener] [outcome] [judgement]', 'a judgement that holds, on a mined run');
});

check('the list of judgements that disagree shows an example once, and says no more than that they disagree', async () => {
  const row = { key: 'case:kept', card: 'case:kept', heading: 'A kept example' };
  const listed = (studio, exceptions) => text(proposalPage(studio).diff({
    exceptions, dropped_rules: [], rulings_met: [], orphans: [], edits_dropped: [], rewritten: [],
  }, 'preview', null));
  const holds = { row, stands: true, judged: {} };
  const fails = { row, stands: false, judged: {} };
  same(listed(true, [holds, { ...holds }]), '[changes] Earlier judgements that disagree. [opener] [outcome] [judgement]', 'one example under two lessons');
  same(listed(false, [holds, { ...holds }]), '[changes] Earlier judgements that disagree. [opener] [outcome] [judgement]', 'one item under two rules, on a mined run');
  same(listed(false, [fails, { ...fails }]), [
    '[changes] Earlier judgements that disagree. [opener] [outcome] [judgement]',
    'This keep is on the example, and the rule is about its claims. A keep on an example does not keep its claims. To hold a claim against a rule, keep the claim itself.',
  ].join(' '), 'a keep that two rules meet and that does not hold, on a mined run');
  same(listed(true, []), '[changes]', 'no judgement disagrees');
});

// ---- the stream of an eval set, on the real stream.js. A check hands it the views a server would send and
// answers its calls. docs/workbench/studio/STREAM.md names the invariants P and M.

const MODEL = { connected: true, label: 'mock', why_not: '' };
const example = (title, more = {}) => ({ key: `case:${title}`, title, input: `Question of ${title}`, answer: `Answer of ${title}.`, points: [], tags: {}, ...more });
const row = (family, state = 'check', more = {}) => ({ id: `x-${family}`, family, example: example(family), state, why: '', working: [], changed: null, ...more });
const streamOf = (tag, rows, more = {}) => ({ tag, rows, said: [], offers: [], prefs: [], ...more });
const studioOf = (more = {}) => ({ project: { id: 'a', name: 'A', stage: 'open' }, model: MODEL, job: null, working: 0, to_land: 0, stream: 't1', ...more });
const saidOf = (id, state, more = {}) => ({
  id, text: 'Make this harder', scope: 'one', target: 'x-f1', family: 'f1', state, say: '', done: 0, of: 1, changed: 0, added: 0, dropped: 0, skipped: 0, undo: false,
  at: '2026-01-01T00:00:00Z', ...more,
});
const rewritten = (by, before, more = {}) => ({ by, how: 'rewritten', say: 'Make this harder', before, undo: true, ...more });

// A text with the words that went in [-…-] and the words that came in {+…+}.
const marked = (node) => {
  if (typeof node === 'string') return node;
  if (node.tag === 'del') return `[-${node.textContent}-]`;
  if (node.tag === 'ins') return `{+${node.textContent}+}`;
  return node.children.map(marked).join(node.tag === 'ul' ? ' | ' : '');
};

// `store` is the browser's store, to open the page a second time as after a reload. `judge` draws the bar that
// judges instead of the stand-in button. `ids` is how many ids the page has handed out before: a real page
// never makes the same id twice, and neither does one that opens on the store of another.
function streamPage({ store, judge, ids = 0 } = {}) {
  const dom = page(store);
  const context = vm.createContext(dom.globals);
  vm.runInContext(`${source('studio-kit.js')}\n;globalThis.StudioKit = StudioKit;`, context, { filename: 'studio-kit.js' });
  vm.runInContext(`${source('stream.js')}\n;globalThis.Stream = Stream;`, context, { filename: 'stream.js' });
  const main = dom.document.createElement('main');
  dom.body.append(main);
  const calls = [];
  const seen = { reads: 0, landed: [], toasts: [], present: [] };
  const studio = { view: null, error: '' };
  const find = (fid) => main.querySelectorAll('[data-fid]').find((one) => one.dataset.fid === fid) ?? null;
  const stream = context.Stream.mount({
    base: '/p/a',
    call: (method, path, body) => new Promise((answer, fail) => calls.push({ method, path, body, answer, fail })),
    uuid: () => `id-${++ids}`,
    toast: (message) => seen.toasts.push(message),
    // The page puts a focus that was lost back where it was. Here nothing does, so a part that was drawn over shows.
    keepFocus: (work) => work(),
    focusFid(fid) {
      const target = find(fid);
      target?.focus();
      return target;
    },
    // `p.cardDown`: the server gives no answer when the card of an example is asked for.
    card: async (key) => {
      if (p.cardDown) throw new Error('The app did not answer.');
      return { key };
    },
    judge(card) {
      if (judge) return judge(card, dom.document);
      const button = dom.document.createElement('button');
      button.setAttribute('data-fid', 'judge:keep');
      button.append(`Keep ${card.key}`);
      return { under: null, bar: button };
    },
    studio: () => studio,
    // As the page does it: a read that fails is told to the stream, and a view that came is handed to it.
    // `p.reads` holds what the next reads bring: 'down' for no answer, or a studio view. With none waiting
    // the read comes and changes nothing.
    readStudio: async () => {
      seen.reads += 1;
      const next = p.reads.shift();
      if (next === 'down') {
        stream.lost?.();
        return false;
      }
      if (next) p.hand(next);
      return true;
    },
    stopJob() {},
    hold: async (work) => work(),
    // `p.reading`: the read of the set after a change takes as long as this promise.
    landed: async (receipt) => {
      seen.landed.push(receipt);
      await p.reading;
    },
    present: (ids) => seen.present.push([...ids]),
  });
  const p = {
    dom, main, calls, seen, stream, find,
    reads: [],
    cardDown: false,
    reading: null,
    // The same, for a part that a check goes on to use.
    need(fid) {
      const found = find(fid);
      if (!found) throw new Error(`nothing on the page is named ${fid}`);
      return found;
    },
    words: context.Stream,
    box: null,
    active: () => dom.document.activeElement,
    to: (path) => calls.filter((call) => call.path === path),
    answer: (call, status, data) => call.answer({ status, data }),
    hand(view) {
      studio.view = view;
      stream.take(view);
    },
    // The page opens. The first studio view names rows the page has not read, so it reads them.
    async start(rows, more = {}, view = studioOf()) {
      stream.show(main);
      p.hand(view);
      await settle();
      p.answer(p.to('/api/studio/stream')[0], 200, streamOf(view.stream, rows, more));
      await settle();
      p.box = find('say');
    },
    listed: () => main.querySelectorAll('button').filter((button) => button.dataset.fid?.startsWith('row:')).map(text),
    open: () => main.querySelectorAll('[aria-current]').map((button) => button.dataset.fid),
    field: (name) => find(`edit:${name}`).children.filter((child) => child.className !== 'stream-hint').map(marked).join(''),
    // What the expert would lose if an element were drawn again: where it is, the focus, the text and the caret.
    held: (el) => ({ on_page: main.contains(el), focus: dom.document.activeElement === el, value: el.value, caret: [el.selectionStart, el.selectionEnd], read_only: Boolean(el.readOnly) }),
    // A key that the page hears, as app.js hands it over.
    press(target, key, more = {}) {
      const event = { key, target, altKey: false, ctrlKey: false, metaKey: false, shiftKey: false, defaultPrevented: false, ...more, preventDefault: () => (event.defaultPrevented = true) };
      stream.key(event);
      return event;
    },
  };
  return p;
}

check('what changed between two texts is told word by word, in reading order', async () => {
  const { wordDiff, pointsDiff } = streamPage().words;
  const told = (before, after) => wordDiff(before, after).map((part) => (part.op === 'same' ? part.text : part.op === 'del' ? `[-${part.text}-]` : `{+${part.text}+}`)).join('');
  same(told('a b', 'a new b'), 'a {+new +}b', 'a word came in');
  same(told('a old b', 'a b'), 'a [-old -]b', 'a word went');
  same(told('The cap was $136 million.', 'The cap was $136.021 million.'), 'The cap was [-$136-]{+$136.021+} million.', 'a word was replaced');
  same(told('one two three four', 'one 2 three 4 five'), 'one [-two-]{+2+} three [-four-]{+4 five+}', 'two places changed');
  same(told('An older answer.', 'Answer of f5.'), '[-An older answer.-]{+Answer of f5.+}', 'a text with no word kept reads whole, the old then the new');
  same(told('It took effect in 2021-22 season.', 'It took effect in 2023-24 season, the first.'), 'It took effect in [-2021-22 season.-]{+2023-24 season, the first.+}', 'two changed words with a space between');
  same(wordDiff('Same text.', 'Same text.'), [{ op: 'same', text: 'Same text.' }], 'nothing changed');
  same(wordDiff('', 'All new.'), [{ op: 'ins', text: 'All new.' }], 'there was no text before');
  same(wordDiff('All gone.', ''), [{ op: 'del', text: 'All gone.' }], 'there is no text now');
  same(wordDiff('', ''), [], 'no text on either side');
  const pairs = [['a b', 'a new b'], ['one two three four', 'one 2 three 4 five'], ['line one\n\nline two', 'line one\nline 2\n'], ['', 'x'], ['x  y', 'y x'], ['An older answer.', 'Answer of f5.'], ['a b ', ' c d']];
  for (const [before, after] of pairs) {
    const parts = wordDiff(before, after);
    const side = (op) => parts.filter((part) => part.op === 'same' || part.op === op).map((part) => part.text).join('');
    same([side('del'), side('ins')], [before, after], `the parts give both texts back for ${JSON.stringify([before, after])}`);
  }
  same(pointsDiff(['Names the year', 'Names the team'], ['Names the season']), [
    [{ op: 'same', text: 'Names the ' }, { op: 'del', text: 'year' }, { op: 'ins', text: 'season' }],
    [{ op: 'del', text: 'Names the team' }],
  ], 'grading points, point by point');
});

check('the sentence by the box says what an instruction may change, and counts the kept examples', async () => {
  const { scopeWords } = streamPage().words;
  const rows = [row('f1'), row('f2', 'kept'), row('f3', 'kept'), row('f4', 'out')];
  same(scopeWords('one', rows, rows[1]), 'Changes only: f2', 'this example');
  same(scopeWords('one', rows, null), 'Open an example to change only that one.', 'this example, with none open');
  same(scopeWords('all', rows, rows[1]), 'Changes all 3 examples in the set, including the 2 you kept.', 'the whole set, with kept examples');
  same(scopeWords('all', [row('f1'), row('f2'), row('f4', 'out')], null), 'Changes all 2 examples in the set.', 'the whole set, with none kept');
  same(scopeWords('all', [row('f1', 'kept')], null), 'Changes the 1 example in the set, including the 1 you kept.', 'a set of one kept example');
  same(scopeWords('all', [row('f1')], null), 'Changes the 1 example in the set.', 'a set of one example');
  same(scopeWords('all', [row('f4', 'out')], null), 'The set has no examples. The model can add some.', 'a set with every example left out');

  const p = streamPage();
  await p.start(rows);
  const said = () => classed(p.main, 'stream-scope-say')[0].textContent;
  const pressed = () => ['one', 'all'].filter((name) => p.find(`scope:${name}`).attrs['aria-pressed'] === 'true');
  same([said(), pressed()], ['Changes only: f1', ['one']], 'on the page, with an example open and no choice made');
  p.find('scope:all').click();
  same([said(), pressed()], ['Changes all 3 examples in the set, including the 2 you kept.', ['all']], 'after Whole set');
  p.find('row:f2').click();
  await settle();
  same(pressed(), ['all'], 'the choice stays when another example opens');
  p.find('scope:one').click();
  same([said(), pressed()], ['Changes only: f2', ['one']], 'after This example');
});

check('each row says its state in words, each filter counts its rows, and a changed row is marked until it is opened', async () => {
  const { stateWords, filterCounts, shown } = streamPage().words;
  const before = example('f5', { answer: 'An older answer.' });
  const rows = [row('f1'), row('f2', 'kept'), row('f3', 'out'), row('f4', 'check', { working: ['s1'] }), row('f5', 'kept', { changed: rewritten('s0', before) }), row('f6')];
  same(rows.slice(0, 3).map(stateWords), ['To check', 'Kept', 'Left out'], 'the states in words');
  same(filterCounts(rows), { all: 6, check: 3, kept: 2, out: 1 }, 'the counts');
  same(filterCounts([]), { all: 0, check: 0, kept: 0, out: 0 }, 'the counts of an empty set');
  same(shown(rows, 'kept', null).map((one) => one.family), ['f2', 'f5'], 'the rows of one filter');
  same(shown(rows, 'kept', 'f1').map((one) => one.family), ['f1', 'f2', 'f5'], 'the open example stays listed under a filter it left');

  const p = streamPage();
  await p.start(rows);
  same(['all', 'check', 'kept', 'out'].map((name) => p.find(`filter:${name}`).textContent), ['All 6', 'To check 3', 'Kept 2', 'Left out 1'], 'the filters on the page');
  same(p.listed(), ['f1 To check', 'f2 Kept', 'f3 Left out', 'f4 To check Working', 'f5 Kept Changed', 'f6 To check'], 'the rows on the page');
  p.find('filter:out').click();
  same(p.listed(), ['f1 To check', 'f3 Left out'], 'the rows under Left out, with f1 open');
  p.find('filter:all').click();
  p.find('row:f5').click();
  await settle();
  same(p.listed()[4], 'f5 Kept', 'the row after it was opened');
  same(p.field('answer'), 'Answer of f5.', 'the open example reads as the text it is now');
});

check('a changed example reads as its new text, and what went shows only after the expert asks for it', async () => {
  const store = new Map();
  const changedRows = () => [
    row('f1', 'check', { changed: rewritten('s0', example('f1', { answer: 'An older answer.', tags: { level: 'easy' } })), example: example('f1', { tags: { level: 'hard' } }) }),
    row('f2', 'check', { changed: rewritten('s9', example('f2', { answer: 'Older two.' })) }),
  ];
  const p = streamPage({ store });
  await p.start(changedRows());
  const told = (page) => classed(page.main, 'stream-changed-block')[0].querySelectorAll('p').map((one) => one.textContent);
  const shows = (page) => [page.field('answer'), page.need('changed:diff').textContent, told(page).slice(1)];
  const CLEAN = ['Answer of f1.', 'Show changes', []];
  const BOTH = ['[-An older answer.-]{+Answer of f1.+}', 'Hide changes', ['The text that went is struck out. The new text is marked.', 'Tags: level was easy and is now hard.']];
  same(shows(p), CLEAN, 'the example opens as the text it is now, with one button that shows what changed');
  same(told(p)[0], 'Changed from your words “Make this harder”.', 'the sentence over the example still says it changed, and from what');
  p.need('changed:diff').click();
  same(shows(p), BOTH, 'Show changes marks what went and what came, in the text and in the tags');
  p.find('row:f2').click();
  await settle();
  same([p.field('answer'), p.need('changed:diff').textContent], ['Answer of f2.', 'Show changes'], 'another changed example still opens as its new text');
  p.find('row:f1').click();
  await settle();
  same(shows(p), BOTH, 'the example the expert asked about still shows its changes');

  const again = streamPage({ store });
  await again.start(changedRows());
  same(shows(again), BOTH, 'after a reload too');
  again.need('changed:diff').click();
  same(shows(again), CLEAN, 'Hide changes gives the plain text back');
  again.need('changed:diff').click();
  again.hand(studioOf({ stream: 't2' }));
  await settle();
  const next = row('f1', 'check', { id: 'x-f1-2', example: example('f1', { answer: 'A third answer.' }), changed: rewritten('s3', example('f1')) });
  again.answer(again.to('/api/studio/stream')[1], 200, streamOf('t2', [next, changedRows()[1]]));
  await settle();
  same([again.field('answer'), again.need('changed:diff').textContent], ['A third answer.', 'Show changes'], 'a later change to the same example opens as its new text again');
  const third = streamPage({ store });
  await third.start([{ ...next, id: 'x-f1' }, changedRows()[1]]);
  same(third.need('changed:diff').textContent, 'Show changes', 'the choice went with the text it was made for, so a text that takes its id later starts plain');
});

check('the open example is found by its family, so it stays open when a change gives it a new id', async () => {
  const { openRow } = streamPage().words;
  same(openRow([row('f1'), row('f2', 'kept', { id: 'x-new' })], 'f2').id, 'x-new', 'a row is found by its family');
  same(openRow([row('f1')], 'x-f1'), null, 'an id is not a family');

  const p = streamPage();
  await p.start([row('f1'), row('f2'), row('f3')]);
  p.find('row:f2').click();
  await settle();
  same([p.open(), p.field('title')], [['row:f2'], 'f2'], 'the example the expert opened');
  const next = async (tag, rows) => {
    p.hand(studioOf({ stream: tag }));
    await settle();
    p.answer(p.to('/api/studio/stream').at(-1), 200, streamOf(tag, rows));
    await settle();
  };
  await next('t2', [row('f1'), row('f2', 'kept', { id: 'x-edited', example: example('f2 with a new title') }), row('f3')]);
  same([p.open(), p.field('title')], [['row:f2'], 'f2 with a new title'], 'after its text was replaced');
  same(p.need('judge:keep').textContent, 'Keep case:x-edited', 'the buttons that judge act on the new example');
  await next('t3', [row('f1'), row('f3')]);
  same([p.open(), p.field('title')], [['row:f3'], 'f3'], 'after it left the set, the example that took its place opens');
});

check('Enter in the box sends one instruction, and Shift with Enter or an empty box sends none', async () => {
  const p = streamPage();
  await p.start([row('f1'), row('f2', 'kept')]);
  const says = () => p.to('/api/studio/say').map((call) => call.body);
  p.box.focus();
  p.box.fire('keydown', { key: 'Enter' });
  p.box.type('   ');
  p.box.fire('keydown', { key: 'Enter' });
  p.box.value = '';
  p.box.type('Make this harder');
  same(p.box.fire('keydown', { key: 'Enter', shiftKey: true }).defaultPrevented, false, 'Shift with Enter is left to the box, which starts a new line');
  await settle();
  same(says(), [], 'instructions sent by an empty box, a box of spaces and Shift with Enter');
  same(p.box.fire('keydown', { key: 'Enter' }).defaultPrevented, true, 'Enter does not start a new line');
  p.box.fire('keydown', { key: 'Enter' });
  await settle();
  same(says(), [{ id: 'id-1', text: 'Make this harder', scope: 'one', target: 'x-f1' }], 'the instruction for the open example, sent once');
  same([p.box.value, p.active() === p.box], ['', true], 'the box is empty and still has the focus');
  p.find('scope:all').click();
  p.box.type('Add 5 harder ones');
  p.box.fire('keydown', { key: 'Enter' });
  p.answer(p.to('/api/studio/say')[0], 202, streamOf('t1', [row('f1'), row('f2', 'kept')], { said: [saidOf('id-1', 'queued')] }));
  await settle();
  same(says()[1], { id: 'id-2', text: 'Add 5 harder ones', scope: 'all', target: null }, 'the instruction for the whole set');
  p.need('suggest:all:1').click();
  await settle();
  same([p.box.value, says().length], ['Make every answer shorter', 2], 'a suggestion fills the box and sends nothing');
});

check('with no model the box is off and says why, and the text can still be edited', async () => {
  const off = { connected: false, label: '', why_not: 'The app was started without a model command.' };
  const offers = [{ id: 'note-1-0', text: 'Fix the date', scope: 'all', target: null }];
  const p = streamPage();
  await p.start([row('f1')], { offers }, studioOf({ model: off }));
  same(p.box.disabled, true, 'the box is off');
  same(classed(p.main, 'stream-off')[0].textContent, 'The app was started without a model command. You can still edit the text and judge each example.', 'why');
  p.box.value = 'Make this harder';
  p.box.fire('keydown', { key: 'Enter' });
  p.need('say:send').click();
  p.need('more:notes').click();
  p.need('offer:run:note-1-0').click();
  await settle();
  same(p.to('/api/studio/say').length, 0, 'instructions sent');
  same(p.need('offer:drop:note-1-0').disabled, false, 'a note can still be dismissed');
  p.need('edit:title').click();
  same(p.active() === p.find('editor:title'), true, 'the title opens for editing');
});

check('an edit is saved when the expert clicks away or presses Cmd with Enter, and Esc saves nothing', async () => {
  const p = streamPage();
  await p.start([row('f1')]);
  const edits = () => p.to('/api/studio/edit');
  p.need('edit:answer').click();
  let editor = p.need('editor:answer');
  same([p.active() === editor, editor.value], [true, 'Answer of f1.'], 'a click opens the text where it is, with the focus');
  editor.type(' More.');
  same(editor.fire('keydown', { key: 'Escape' }).defaultPrevented, true, 'Esc is taken by the editor');
  await settle();
  same([edits().length, p.find('editor:answer'), p.field('answer')], [0, null, 'Answer of f1.'], 'after Esc: nothing sent, the editor is closed, the old text is back');
  same(p.active() === p.find('edit:answer'), true, 'the focus is on the text again');
  p.need('edit:answer').click();
  p.box.focus();
  await settle();
  same([edits().length, p.find('editor:answer')], [0, null], 'a text that was opened and not changed is closed, and nothing is sent');

  p.need('edit:answer').click();
  editor = p.need('editor:answer');
  editor.type(' More.');
  p.box.focus();
  await settle();
  same(edits().map((call) => call.body), [{ by: 'id-1', id: 'x-f1', family: 'f1', title: 'f1', input: 'Question of f1', answer: 'Answer of f1. More.', points: [] }], 'the edit sent when the expert clicked away');
  const edited = row('f1', 'kept', { id: 'x-2', example: example('f1', { answer: 'Answer of f1. More.' }), changed: { by: 'id-1', how: 'edited', say: '', before: example('f1'), undo: true } });
  p.answer(edits()[0], 200, { receipt: { seq: 2 }, stream: streamOf('t2', [edited]) });
  await settle();
  same([p.find('editor:answer'), p.field('answer')], [null, 'Answer of f1. More.'], 'after the save the editor is closed and the example reads as the saved text');
  same(classed(p.main, 'stream-changed-say')[0].textContent, 'You edited this.', 'the sentence over the example');
  same(p.seen.landed, [{ seq: 2 }], 'the page reads the set again, as after a commit');

  p.need('edit:input').click();
  editor = p.need('editor:input');
  editor.type(' Why?');
  same(editor.fire('keydown', { key: 'Enter' }).defaultPrevented, false, 'Enter alone starts a new line in a long text');
  editor.fire('keydown', { key: 'Enter', metaKey: true });
  await settle();
  same(edits().length, 2, 'edits sent after Cmd with Enter');
  same(edits()[1].body, { by: 'id-2', id: 'x-2', family: 'f1', title: 'f1', input: 'Question of f1 Why?', answer: 'Answer of f1. More.', points: [] }, 'the second edit names the example as the first left it');

  p.need('edit:points').click();
  editor = p.need('editor:points');
  editor.type('Names the year\n\n  Names the team  \n');
  editor.fire('keydown', { key: 'Enter', ctrlKey: true });
  p.need('edit:title').click();
  p.need('editor:title').blur();
  await settle();
  same(edits().length, 2, 'an edit waits for the one before it, and a text that was not changed is not sent');
  p.answer(edits()[1], 200, { receipt: { seq: 3 }, stream: streamOf('t3', [{ ...edited, id: 'x-3', example: { ...edited.example, input: 'Question of f1 Why?' } }]) });
  await settle();
  same(edits()[2].body, { by: 'id-3', id: 'x-3', family: 'f1', title: 'f1', input: 'Question of f1 Why?', answer: 'Answer of f1. More.', points: ['Names the year', 'Names the team'] }, 'grading points go one on each line');
});

check('an edit the server refuses stays open with the typed text, and its sentence shows under the field', async () => {
  const p = streamPage();
  await p.start([row('f1')]);
  const edits = () => p.to('/api/studio/edit');
  const under = () => classed(classed(p.main, 'stream-field-title')[0], 'error').map((one) => one.textContent);
  p.need('edit:title').click();
  const editor = p.need('editor:title');
  editor.value = '';
  editor.type('A better title');
  editor.setSelectionRange(2, 8);
  editor.fire('keydown', { key: 'Enter' });
  await settle();
  same(p.held(editor).read_only, true, 'the text cannot change while it is on its way');
  p.answer(edits()[0], 409, { say: 'Another example already has this text.' });
  await settle();
  same(p.find('editor:title') === editor, true, 'the editor is still open');
  same(p.held(editor), { on_page: true, focus: true, value: 'A better title', caret: [2, 8], read_only: false }, 'the typed text, the caret and the focus');
  same(under(), ['Another example already has this text.'], 'the sentence under the field');
  same(p.listed(), ['f1 To check Not saved'], 'the row says that its text is not saved');
  // A 409 can mean that what the page holds of the set is old, so it asks what is current. Here nothing moved.
  same([p.seen.reads, p.to('/api/studio/stream').length], [1, 1], 'after a refusal that can come from an old set the page asks what is current, and rows that did not move are not read again');
  same([p.held(editor).value, under()], ['A better title', ['Another example already has this text.']], 'a set that did not change leaves the editor and its sentence as they are');

  editor.fire('keydown', { key: 'Enter' });
  await settle();
  same(edits()[1].body.by, edits()[0].body.by, 'the same text sent again is the same edit');
  p.answer(edits()[1], 422, { say: 'Keep the title under 120 characters.' });
  await settle();
  same([under(), editor.value], [['Keep the title under 120 characters.'], 'A better title'], 'a second refusal');
  same([p.seen.reads, p.to('/api/studio/stream').length], [1, 1], 'a refusal about the text itself does not make the page ask again');
  editor.setSelectionRange(14, 14);
  editor.type('!');
  editor.fire('keydown', { key: 'Enter' });
  await settle();
  same([edits()[2].body.by === edits()[0].body.by, edits()[2].body.title], [false, 'A better title!'], 'a changed text is a new edit');
});

check('what is ready is landed once, however many reads say that it waits', async () => {
  const p = streamPage();
  await p.start([row('f1')]);
  const lands = () => p.to('/api/studio/land');
  p.hand(studioOf({ to_land: 1 }));
  p.hand(studioOf({ to_land: 1 }));
  await settle();
  p.hand(studioOf({ to_land: 2 }));
  await settle();
  same(lands().map((call) => [call.method, call.body]), [['POST', {}]], 'landings sent while the first is on its way');
  const landed = row('f1', 'check', { id: 'x-2', example: example('f1', { answer: 'A harder answer.' }), changed: rewritten('s1', example('f1')) });
  p.answer(lands()[0], 200, { receipt: { seq: 4 }, stream: streamOf('t2', [landed]) });
  await settle();
  same(p.seen.landed, [{ seq: 4 }], 'after a landing with a receipt the page reads the set again');
  same(p.field('answer'), 'A harder answer.', 'the text changed in place');
  same(classed(p.main, 'stream-changed-say')[0].textContent, 'Changed from your words “Make this harder”.', 'the sentence over the example');
  p.hand(studioOf({ stream: 't2' }));
  await settle();
  same(p.to('/api/studio/stream').length, 1, 'the rows that came with the landing are not read a second time');

  p.hand(studioOf({ to_land: 1, stream: 't2' }));
  await settle();
  same(lands().length, 2, 'a later instruction is landed too');
  p.answer(lands()[1], 200, { receipt: null, stream: streamOf('t2', [landed]) });
  await settle();
  p.hand(studioOf({ to_land: 1, stream: 't2' }));
  await settle();
  same([lands().length, p.seen.landed.length], [2, 1], 'a landing that landed nothing is not asked for again at once');
  await p.dom.tick();
  p.hand(studioOf({ to_land: 1, stream: 't2' }));
  await settle();
  same(lands().length, 3, 'it is asked for again after the next timed read');
  p.answer(lands()[2], 200, { receipt: null, stream: streamOf('t3', [landed]) });
  await settle();
  same(p.seen.landed, [{ seq: 4 }, null], 'a set that nobody judged moves with no receipt, and the page reads it again too');
});

check('an older answer never replaces newer rows', async () => {
  const p = streamPage();
  await p.start([row('f1')]);
  p.box.type('Add one');
  p.box.fire('keydown', { key: 'Enter' });
  await settle();
  p.hand(studioOf({ stream: 't2' }));
  await settle();
  p.answer(p.to('/api/studio/stream')[1], 200, streamOf('t2', [row('f1'), row('f2')]));
  await settle();
  p.answer(p.to('/api/studio/say')[0], 202, streamOf('t1', [row('f1')], { said: [saidOf('id-1', 'queued')] }));
  await settle();
  same(p.listed(), ['f1 To check', 'f2 To check'], 'the rows of the read that was sent later');
});

check('while the model works the page asks once a second, reads the rows only when they moved, and stops when the work ends', async () => {
  const p = streamPage();
  await p.start([row('f1')]);
  const reads = () => p.to('/api/studio/stream').length;
  same(p.dom.timers.size, 0, 'reads planned while nothing works');
  p.hand(studioOf({ working: 1 }));
  p.hand(studioOf({ working: 1 }));
  same(p.dom.timers.size, 1, 'reads planned while the model works');
  await p.dom.tick();
  same([p.seen.reads, p.dom.timers.size], [1, 1], 'the page asked, and plans to ask again though no view came');
  same(reads(), 1, 'the rows are not read again while their tag is the same');
  p.hand(studioOf({ working: 1, stream: 't2' }));
  p.hand(studioOf({ working: 1, stream: 't2' }));
  await settle();
  same(reads(), 2, 'one read of the rows for a tag that moved, though two views named it');
  p.answer(p.to('/api/studio/stream')[1], 200, streamOf('t2', [row('f1', 'check', { working: ['s1'] })], { said: [saidOf('s1', 'running')] }));
  await settle();
  same(p.listed(), ['f1 To check Working'], 'the row shows that the model works on it');
  same(classed(p.main, 'stream-working')[0].textContent, 'The model is working on this example.', 'the open example says so too');
  p.hand(studioOf({ stream: 't2' }));
  same(p.dom.timers.size, 0, 'reads planned after the work ended');
  p.hand(studioOf({ stream: 't9' }));
  await settle();
  p.answer(p.to('/api/studio/stream')[2], 200, streamOf('t8', [row('f1')]));
  await settle();
  p.hand(studioOf({ stream: 't9' }));
  await settle();
  same(reads(), 3, 'a server whose two tags never agree is asked once for a tag, not in a loop');
});

// Everything a server can do to the page while the expert types: a read that shows the model at work on the
// open example, a landing that rewrites that example and adds one, a redraw by the page, and a fresh read.
async function storm(p, n, first = 'f1 To check') {
  const before = example('f1');
  p.hand(studioOf({ working: 1, stream: `w${n}` }));
  await settle();
  p.answer(p.to('/api/studio/stream').at(-1), 200, streamOf(`w${n}`, [row('f1', 'check', { working: [`s${n}`] }), row('f2')], { said: [saidOf(`s${n}`, 'running')] }));
  await settle();
  p.hand(studioOf({ to_land: 1, stream: `w${n}` }));
  await settle();
  const rows = [row('f1', 'check', { id: `x-f1-${n}`, example: example('f1', { answer: `Harder answer ${n}.` }), changed: rewritten(`s${n}`, before) }), row('f2'), row('f3')];
  const landed = streamOf(`l${n}`, rows, { said: [saidOf(`s${n}`, 'landed', { changed: 1, added: 1, undo: true })] });
  p.answer(p.to('/api/studio/land').at(-1), 200, { receipt: { seq: n }, stream: landed });
  await settle();
  p.stream.show(p.main);
  p.stream.reload();
  await settle();
  p.answer(p.to('/api/studio/stream').at(-1), 200, landed);
  await settle();
  p.hand(studioOf({ stream: `l${n}` }));
  await settle();
  same(p.listed(), [first, 'f2 To check', 'f3 To check'], `the rows after landing ${n}`);
}

check('a read, a landing and a redraw leave the box and an open editor as they are: the text, the caret and the focus', async () => {
  const p = streamPage();
  await p.start([row('f1'), row('f2')]);
  p.box.focus();
  p.box.type('Make this hard');
  p.box.setSelectionRange(4, 9);
  const box = p.held(p.box);
  await storm(p, 1);
  same([p.find('say') === p.box, p.held(p.box)], [true, box], 'the box after the first landing');
  same(box, { on_page: true, focus: true, value: 'Make this hard', caret: [4, 9], read_only: false }, 'the box before it');
  same(p.field('answer'), 'Harder answer 1.', 'the landing did change the open example');

  p.need('edit:answer').click();
  const editor = p.need('editor:answer');
  editor.type(' And one more case.');
  editor.setSelectionRange(3, 11);
  const typing = p.held(editor);
  await storm(p, 2, 'f1 To check Not saved');
  same([p.find('editor:answer') === editor, p.held(editor)], [true, typing], 'the open editor after a landing that rewrote its example');
  same(typing, { on_page: true, focus: true, value: 'Harder answer 1. And one more case.', caret: [3, 11], read_only: false }, 'the editor before it');
  same([p.to('/api/studio/edit').length, p.box.value], [0, 'Make this hard'], 'nothing was saved for the expert, and the box still holds its text');

  const button = p.need('row:f2');
  p.hand(studioOf({ stream: 'l2' }));
  p.stream.show(p.main);
  await settle();
  same(p.find('row:f2') === button, true, 'a read that changed nothing leaves every button in place, so a click is not lost');
});

check('Undo names the change that made the text, and is offered only where the server allows it', async () => {
  const p = streamPage();
  const said = [saidOf('say-7', 'landed', { changed: 1, undo: true, say: 'Asked for one more case.' }), saidOf('say-8', 'running', { scope: 'all', target: null, family: null, done: 3, of: 9 })];
  await p.start([row('f1', 'check', { changed: rewritten('say-7', example('f1', { answer: 'An older answer.' })) })], { said, prefs: [{ id: 'p1', say: 'Use full sentences.' }] });
  same(classed(p.main, 'stream-said').map((line) => all(line, 'strong')[0].textContent), ['Working. 3 of 9 done.', 'Done. 1 example changed.'], 'what became of each instruction, in words, the newest first');
  same([Boolean(p.find('said:undo:say-7')), Boolean(p.find('said:stop:say-7')), Boolean(p.find('said:undo:say-8')), Boolean(p.find('said:stop:say-8'))], [true, false, false, true],
    'Undo once an instruction landed, Stop while it runs');
  p.need('more:prefs').click();
  same([classed(p.main, 'stream-panel-say')[0].textContent, classed(p.main, 'stream-pref-say').map((one) => one.textContent)],
    ['The model keeps these in mind for every later instruction.', ['Use full sentences.']], 'a preference, behind its count');
  p.need('more:close').click();
  const undos = () => p.to('/api/studio/undo').map((call) => call.body);
  p.need('changed:undo').click();
  p.need('changed:undo').click();
  p.need('said:undo:say-7').click();
  await settle();
  same(undos(), [{ id: 'say-7' }], 'the change named, once, though Undo was pressed three times');
  p.answer(p.to('/api/studio/undo')[0], 409, { say: 'A later change is built on this one. Undo that one first.' });
  await settle();
  same(classed(p.main, 'stream-changed-block')[0].querySelectorAll('p').at(-1).textContent, 'A later change is built on this one. Undo that one first.', 'a refusal, in the words of the server');
  p.need('changed:undo').click();
  await settle();
  const restored = row('f1', 'check', { id: 'x-0', example: example('f1', { answer: 'An older answer.' }), changed: { by: 'u-1', how: 'restored', say: '', before: null, undo: false } });
  p.answer(p.to('/api/studio/undo')[1], 200, { receipt: { seq: 9 }, stream: streamOf('t2', [restored], { said: [saidOf('say-7', 'undone')] }) });
  await settle();
  same([p.field('answer'), p.find('changed:undo'), p.seen.landed], ['An older answer.', null, [{ seq: 9 }]], 'the earlier text is back, with no Undo of its own');
  same(classed(p.main, 'stream-changed-say')[0].textContent, 'This is the earlier text, brought back.', 'the sentence over the example');
});

check('a note from before runs once as the instruction it is, and a line can be stopped or its preference removed', async () => {
  const offers = [{ id: 'note-1-0', text: 'Fix the date', scope: 'one', target: 'x-f1' }, { id: 'note-2-0', text: 'Add two harder ones', scope: 'all', target: null }];
  const p = streamPage();
  await p.start([row('f1')], { offers, said: [saidOf('s1', 'running')], prefs: [{ id: 'p1', say: 'Use full sentences.' }] });
  const sent = () => p.calls.slice(1).map((call) => [call.path, call.body]);
  p.need('more:notes').click();
  p.need('offer:run:note-1-0').click();
  p.need('offer:run:note-1-0').click();
  await settle();
  same(sent(), [['/api/studio/say', offers[0]]], 'the note, as the instruction the server offered, sent once');
  p.need('offer:drop:note-2-0').click();
  p.need('said:stop:s1').click();
  p.need('more:prefs').click();
  p.need('pref:forget:p1').click();
  await settle();
  same(sent().slice(1), [['/api/studio/said/note-2-0/stop', {}], ['/api/studio/said/s1/stop', {}], ['/api/studio/prefs/p1/forget', {}]], 'Dismiss, Stop and Remove');

  const q = streamPage();
  await q.start([row('f1')], { offers });
  q.need('more:notes').click();
  q.need('offer:all').click();
  q.need('offer:all').click();
  await settle();
  q.need('offer:run:note-2-0').click();
  await settle();
  same(classed(classed(q.main, 'stream-activity')[0], 'stream-item').length, 2, 'a second click on Run all adds no line: each note waits once');
  q.answer(q.to('/api/studio/say')[0], 202, streamOf('t2', [row('f1')], { offers: [offers[1]], said: [saidOf('note-1-0', 'queued')] }));
  await settle();
  same(q.to('/api/studio/say').map((call) => call.body.id), ['note-1-0', 'note-2-0'], 'Run all goes note by note, and does not send again a note that is on its way');
  const { saidWords, saidNotes, changedWords } = p.words;
  same([
    saidWords(saidOf('s', 'queued')), saidWords(saidOf('s', 'running')), saidWords(saidOf('s', 'ready')), saidWords(saidOf('s', 'answered')),
    saidWords(saidOf('s', 'failed')), saidWords(saidOf('s', 'stopped')), saidWords(saidOf('s', 'undone')),
    saidWords(saidOf('s', 'landed', { changed: 4, added: 1, dropped: 2 })), saidWords(saidOf('s', 'landed', { changed: 1, skipped: 2 })), saidWords(saidOf('s', 'landed', { skipped: 1 })),
  ], [
    'Waiting its turn.', 'Working.', 'Done. Putting it into the set.', 'Answered. Nothing changed.', 'It did not work.', 'Stopped.', 'Undone.',
    'Done. 4 examples changed, 1 added, 2 left out.', 'Done. 1 example changed.', 'Done.',
  ], 'the state of an instruction in a few words');
  same([saidNotes(saidOf('s', 'landed', { changed: 1, skipped: 2 })), saidNotes(saidOf('s', 'landed', { skipped: 1 })), saidNotes(saidOf('s', 'landed', { changed: 1 })), saidNotes(saidOf('s', 'undone', { skipped: 1 }))], [
    ['2 examples were skipped because they were changed or judged meanwhile.'], ['1 example was skipped because it was changed or judged meanwhile.'], [], [],
  ], 'the examples an instruction skipped, said under its line');
  same([
    changedWords({ how: 'edited', say: '' }), changedWords({ how: 'added', say: 'Add 5 harder ones' }), changedWords({ how: 'rewritten', say: 'Fix it with the 2023 agreement.' }),
    changedWords({ how: 'rewritten', say: '' }),
  ], ['You edited this.', 'Added from your words “Add 5 harder ones”.', 'Changed from your words “Fix it with the 2023 agreement.”', 'Changed.'], 'where a change came from');
});

check('j and k move through the list, Cmd with K goes to the box, and a key typed into a text moves nothing', async () => {
  const p = streamPage();
  await p.start([row('f1'), row('f2', 'kept'), row('f3')]);
  const { body } = p.dom;
  p.press(body, 'j');
  await settle();
  same(p.open(), ['row:f2'], 'after j');
  p.press(body, 'j');
  p.press(body, 'j');
  await settle();
  same(p.open(), ['row:f3'], 'j on the last row stays there');
  p.need('filter:check').click();
  p.press(body, 'k');
  await settle();
  same(p.open(), ['row:f1'], 'k goes to the row before, among the rows that are listed');
  same([p.press(p.box, 'j').defaultPrevented, p.press(body, 'j', { ctrlKey: true }).defaultPrevented, p.open()], [false, false, ['row:f1']], 'j typed into the box, and Ctrl with j');
  const key = p.press(body, 'k', { metaKey: true });
  same([key.defaultPrevented, p.active() === p.box, p.open()], [true, true, ['row:f1']], 'Cmd with K');
  p.box.blur();
  p.press(body, 'K', { ctrlKey: true });
  same(p.active() === p.box, true, 'Ctrl with K');
});

check('the strip shows what is new, newest first, and the rest is a count that opens its list', async () => {
  const { stripOf } = streamPage().words;
  const ids = (list) => list.map((one) => one.id);
  const history = [saidOf('s1', 'landed'), saidOf('s2', 'failed'), saidOf('s3', 'running'), saidOf('s4', 'answered'), saidOf('s5', 'queued')];
  const told = stripOf(history);
  same([ids(told.now), told.last.id, ids(told.earlier)], [['s5', 's4', 's3'], 's4', ['s2', 's1']], 'what is not finished and the newest finished one are shown, the rest is earlier');
  same([stripOf([]).now, stripOf([]).last, stripOf([]).earlier], [[], null, []], 'no instruction yet');
  same(ids(stripOf([saidOf('s1', 'running')]).now), ['s1'], 'only one that works');

  const offers = [{ id: 'note-1-0', text: 'Fix the date', scope: 'one', target: 'x-f1' }, { id: 'note-2-0', text: 'Add two harder ones', scope: 'all', target: null }];
  const said = [
    saidOf('s1', 'landed', { changed: 1, say: 'Corrected the answer.' }),
    saidOf('s2', 'landed', { changed: 1, undo: true, say: 'Asked for one case where the rule does not apply.' }),
    saidOf('s3', 'running', { text: 'Tie every answer to the agreement', scope: 'all', target: null, family: null, done: 2, of: 9 }),
  ];
  const p = streamPage();
  await p.start([row('f1'), row('f2')], { said, offers, prefs: [{ id: 'p1', say: 'Use full sentences.' }] });
  const strip = classed(p.main, 'stream-activity')[0];
  const panel = classed(p.main, 'stream-panel')[0];
  const lines = (part) => classed(part, 'stream-item').map((line) => classed(line, 'stream-said-line')[0].children.map(text).filter(Boolean).join(' | '));
  same(lines(strip), ['Tie every answer to the agreement | on the whole set | Working. 2 of 9 done. | Stop', 'Make this harder | on f1 | Done. 1 example changed. | Undo'],
    'one line for each: the words, the example, the state and its one button');
  same(classed(strip, 'stream-said-more').map((one) => one.textContent), ['Asked for one case where the rule does not apply.'], 'what the model said about the newest finished one, on a line of its own');
  same(classed(strip, 'stream-said-text').map((one) => one.attrs.title), ['Tie every answer to the agreement', 'Make this harder'], 'words that are cut can be read whole');
  same(classed(strip, 'stream-count').map((one) => [one.textContent, one.attrs['aria-expanded']]), [['Notes to run 2', 'false'], ['Earlier instructions 1', 'false'], ['The model remembers 1', 'false']],
    'the counts of what is not shown');
  same([panel.hidden, panel.children.length, p.find('offer:run:note-1-0'), p.find('pref:forget:p1')], [true, 0, null, null], 'at rest no list is open');

  p.need('more:earlier').click();
  same([panel.hidden, classed(panel, 'stream-panel-say')[0].textContent, lines(panel)], [false, 'Your earlier instructions, newest first.', ['Make this harder | on f1 | Done. 1 example changed.']], 'the earlier instructions');
  same(classed(panel, 'stream-said-more').map((one) => one.textContent), ['Corrected the answer.'], 'each with what the model said');
  same(p.need('more:earlier').attrs['aria-expanded'], 'true', 'the count says that its list is open');
  same(lines(strip).length, 2, 'the strip keeps its lines while a list is open');
  p.need('more:notes').click();
  same([lines(panel), Boolean(p.find('offer:all')), p.need('more:earlier').attrs['aria-expanded']], [['Fix the date | on f1 | Run Dismiss', 'Add two harder ones | about the whole set | Run Dismiss'], true, 'false'],
    'another count opens its list in place of the first');
  p.need('more:close').click();
  same([panel.hidden, p.active() === p.find('more:notes')], [true, true], 'Close closes the list, and the focus goes back to its count');
  p.need('more:prefs').click();
  const esc = p.press(p.box, 'Escape');
  same([esc.defaultPrevented, panel.hidden, p.press(p.box, 'Escape').defaultPrevented], [true, true, false], 'Esc closes the list that is open, and is left alone when none is');

  p.need('more:notes').click();
  p.hand(studioOf({ stream: 't2' }));
  await settle();
  p.answer(p.to('/api/studio/stream').at(-1), 200, streamOf('t2', [row('f1'), row('f2')], { said }));
  await settle();
  same([panel.hidden, p.find('more:notes'), classed(strip, 'stream-count').map((one) => one.textContent)], [true, null, ['Earlier instructions 1']], 'a list that has nothing left closes, and its count goes');
});

check('a landed instruction says when some of the model\'s answers could not be used', async () => {
  const { saidNotes } = streamPage().words;
  same([
    saidNotes(saidOf('s', 'landed', { changed: 7, failed: 2 })), saidNotes(saidOf('s', 'landed', { changed: 7, failed: 1 })),
    saidNotes(saidOf('s', 'landed', { changed: 7 })), saidNotes(saidOf('s', 'failed', { failed: 2 })),
  ], [
    ['2 answers of the model could not be used, so some examples were not changed. Look at what changed before you send it again.'],
    ['1 answer of the model could not be used, so some examples were not changed. Look at what changed before you send it again.'], [], [],
  ], 'the part of an instruction that was not done, in words');

  // On the page, after a landing that put in only a part of what was asked.
  const sweep = { text: 'Make them all harder', scope: 'all', target: null, family: null, of: 9 };
  const p = streamPage();
  await p.start([row('f1'), row('f2')], { said: [saidOf('s1', 'running', { ...sweep, done: 9 })] });
  p.hand(studioOf({ to_land: 1 }));
  await settle();
  const landed = [row('f1', 'check', { id: 'x-2', example: example('f1', { answer: 'A harder answer.' }), changed: rewritten('s1', example('f1')) }), row('f2')];
  p.answer(p.to('/api/studio/land')[0], 200, { receipt: { seq: 2 }, stream: streamOf('t2', landed, { said: [saidOf('s1', 'landed', { ...sweep, done: 9, changed: 1, failed: 1, undo: true, say: 'Went through the set.' })] }) });
  await settle();
  same(classed(p.main, 'stream-said-more')[0].textContent,
    'Went through the set. 1 answer of the model could not be used, so some examples were not changed. Look at what changed before you send it again.', 'the line under the instruction');
  same(classed(p.main, 'sr-only').at(-1).textContent,
    'Your instruction “Make them all harder”. Done. 1 example changed. 1 answer of the model could not be used, so some examples were not changed. Look at what changed before you send it again.',
    'what a screen reader hears');
});

check('an instruction that rewrote kept examples says they are back in To check, and each example says why it waits', async () => {
  const { saidNotes } = streamPage().words;
  same([
    saidNotes(saidOf('s', 'landed', { changed: 9, unkept: 5 })), saidNotes(saidOf('s', 'landed', { changed: 1, unkept: 1 })), saidNotes(saidOf('s', 'landed', { changed: 2, unkept: 2, skipped: 1 })),
    saidNotes(saidOf('s', 'landed', { changed: 3 })), saidNotes(saidOf('s', 'undone', { changed: 3, unkept: 2 })),
  ], [
    ['5 examples you had kept are back in To check, because their text is new.'], ['1 example you had kept is back in To check, because its text is new.'],
    ['2 examples you had kept are back in To check, because their text is new.', '1 example was skipped because it was changed or judged meanwhile.'], [], [],
  ], 'the kept examples an instruction changed, in words');

  const before = example('f1', { answer: 'An older answer.' });
  const rows = [
    row('f1', 'check', { changed: rewritten('s1', before, { was_kept: true }) }),
    row('f2', 'kept', { changed: rewritten('s1', example('f2', { answer: 'Older.' }), { was_kept: true }) }),
    row('f3', 'check', { changed: rewritten('s1', example('f3', { answer: 'Older.' })) }),
    row('f4', 'out', { changed: rewritten('s1', example('f4', { answer: 'Older.' }), { was_kept: true }) }),
  ];
  const said = [saidOf('s1', 'landed', { text: 'Make them all harder', scope: 'all', target: null, family: null, changed: 4, unkept: 3, undo: true, say: 'Went through the set.' })];
  const p = streamPage();
  await p.start(rows, { said });
  same(classed(p.main, 'stream-said-more')[0].textContent, 'Went through the set. 3 examples you had kept are back in To check, because their text is new.', 'the line of the instruction');
  same(classed(p.main, 'sr-only').at(-1).textContent, 'Your instruction “Make them all harder”. Done. 4 examples changed. 3 examples you had kept are back in To check, because their text is new.',
    'what a screen reader hears');
  const waits = () => classed(p.main, 'stream-changed-kept').map((one) => one.textContent);
  same(waits(), ['You kept the earlier text. This text is new, so it waits for your check.'], 'an example the expert had kept, and a model rewrote');
  for (const [family, why] of [['f2', 'the expert kept the new text since'], ['f3', 'the expert had not kept the earlier text'], ['f4', 'the example is left out']]) {
    p.need(`row:${family}`).click();
    await settle();
    same([p.open(), waits()], [[`row:${family}`], []], `no such sentence when ${why}`);
  }
});

check('what is typed in the box survives a reload, and is gone once it is sent', async () => {
  const store = new Map();
  const first = streamPage({ store });
  await first.start([row('f1')]);
  first.box.focus();
  first.box.type('Make this harder, and name the season');
  first.need('scope:all').click();

  const again = streamPage({ store });
  await again.start([row('f1')]);
  same([again.box.value, again.need('scope:all').attrs['aria-pressed'], again.need('say:send').disabled], ['Make this harder, and name the season', 'true', false], 'after a reload: the text, the scope and a Send that is on');
  again.box.fire('keydown', { key: 'Enter' });
  await settle();
  same(again.to('/api/studio/say').map((call) => call.body.text), ['Make this harder, and name the season'], 'the text that was kept is sent as it is');

  const third = streamPage({ store });
  await third.start([row('f1')]);
  same(third.box.value, '', 'after it was sent, a reload opens an empty box');
  third.need('suggest:all:0').click();
  const fourth = streamPage({ store });
  await fourth.start([row('f1')]);
  same(fourth.box.value, 'Add 5 harder ones', 'a suggestion that filled the box is kept too');

  const other = streamPage({ store: new Map([['evalstudio:stream:/p/a', JSON.stringify({ draft: 'x'.repeat(2500) })], ['evalstudio:stream:/p/b', JSON.stringify({ draft: 'for another set' })]]) });
  await other.start([row('f1')]);
  same(other.box.value.length, 2000, 'a kept text longer than one instruction may be is cut to that length, and the text of another eval set is not read');
});

// ---- fix round 2: an editor and the example under it, the outbox, and a server that does not answer

// What the page says under an editor whose example changed: the sentence, the name of the text, the text of
// the example as it is now, and the buttons.
function movedNote(p, field) {
  const note = classed(classed(p.main, `stream-field-${field}`)[0], 'stream-moved')[0];
  if (!note) return null;
  const one = (name) => classed(note, name)[0].textContent;
  return { say: one('stream-moved-say'), label: one('label'), now: one('stream-moved-text'), buttons: note.querySelectorAll('button').map((button) => button.textContent) };
}
const MOVED = 'This example changed while you typed. Your text is still here.';
// A click with the mouse: the button takes the focus, and then it acts.
const press = (button) => {
  button.focus();
  button.click();
};
// A model rewrote the answer of f1: the example has a new id, and the row says what it replaced.
const modelRow = (id, answer) => row('f1', 'check', { id, example: example('f1', { answer }), changed: rewritten('s1', example('f1')) });
async function lands(p, rows, tag) {
  p.hand(studioOf({ to_land: 1 }));
  await settle();
  p.answer(p.to('/api/studio/land').at(-1), 200, { receipt: { seq: 2 }, stream: streamOf(tag, rows) });
  await settle();
}

check('a rewrite that lands under an open editor is never saved over: only Save my text sends the words, against the new text', async () => {
  const p = streamPage();
  await p.start([row('f1'), row('f2')]);
  const edits = () => p.to('/api/studio/edit').map((call) => call.body);
  p.need('edit:title').click();
  const editor = p.need('editor:title');
  editor.type(' typed');
  editor.setSelectionRange(2, 5);
  const typing = p.held(editor);
  await lands(p, [modelRow('x-model', 'A model answer.'), row('f2')], 't2');
  same([p.find('editor:title') === editor, p.held(editor)], [true, typing], 'the editor after the landing: its words, its caret and the focus');
  p.box.focus();
  await settle();
  same(edits(), [], 'a click away saves nothing: the keep of the expert never goes on an answer they were not shown');
  same([p.find('editor:title') === editor, editor.value], [true, 'f1 typed'], 'the editor stays open with the typed words');
  same(movedNote(p, 'title'), { say: MOVED, label: 'The title now', now: 'f1', buttons: ['Save my text', 'Drop my text'] }, 'what the page says under the editor');
  const reads = classed(classed(p.main, 'stream-field-title')[0], 'stream-moved')[0].textContent;
  same(reads.indexOf('Save my text') < reads.indexOf('The title now'), true, 'the buttons come with the sentence and before the new text, so a long text does not push them out of sight');
  same(p.field('answer'), 'A model answer.', 'the new answer shows beside it');
  same(p.listed(), ['f1 To check Not saved', 'f2 To check'], 'the row says that its text is not saved');
  editor.focus();
  editor.fire('keydown', { key: 'Enter' });
  await settle();
  same([edits(), p.active() === p.need('editor:over:title')], [[], true], 'the key that saves sends nothing, and goes to the button that does');
  press(p.need('editor:over:title'));
  await settle();
  same(edits(), [{ by: 'id-1', id: 'x-model', family: 'f1', title: 'f1 typed', input: 'Question of f1', answer: 'A model answer.', points: [] }],
    'Save my text sends the words with the text the expert now has in front of them');
  same([p.find('editor:over:title'), p.active() === editor], [null, true], 'the button is gone while the words are on their way, and the focus is with the words');
  const saved = row('f1', 'kept', { id: 'x-3', example: example('f1 typed', { key: 'case:x-3', input: 'Question of f1', answer: 'A model answer.' }), changed: { by: 'edit:id-1', how: 'edited', say: '', before: example('f1'), undo: true } });
  p.answer(p.to('/api/studio/edit')[0], 200, { receipt: { seq: 3 }, stream: streamOf('t3', [saved, row('f2')]) });
  await settle();
  same([p.find('editor:title'), movedNote(p, 'title'), p.listed()], [null, null, ['f1 typed Kept', 'f2 To check']], 'after the save the editor is closed and nothing is marked');
  same(p.active() === p.need('edit:title'), true, 'the focus is on the saved text, and not lost with the button that went');
});

check('an edit names the row, the family and the text the editor opened on, and a refusal because the example changed keeps the words and shows the new text', async () => {
  const p = streamPage();
  await p.start([row('f1')]);
  const edits = () => p.to('/api/studio/edit');
  const reads = () => p.to('/api/studio/stream');
  p.need('edit:answer').click();
  const editor = p.need('editor:answer');
  editor.type(' More.');
  editor.setSelectionRange(3, 9);
  editor.fire('keydown', { key: 'Enter', metaKey: true });
  await settle();
  same(edits().map((call) => call.body), [{ by: 'id-1', id: 'x-f1', family: 'f1', title: 'f1', input: 'Question of f1', answer: 'Answer of f1. More.', points: [] }],
    'the edit: the row and the family the editor opened on, and its text with the one field changed');
  // A model rewrote the example in the meantime, and this page has not read that yet.
  p.reads.push(studioOf({ stream: 't2' }));
  p.answer(edits()[0], 409, { say: MOVED });
  await settle();
  const typing = { on_page: true, focus: true, value: 'Answer of f1. More.', caret: [3, 9], read_only: false };
  same([p.find('editor:answer') === editor, p.held(editor)], [true, typing], 'after the refusal the editor is open, with its words, its caret and the focus');
  same([p.seen.reads, reads().length], [1, 2], 'the page asks what is current and reads the rows that moved, to show what the example holds now');
  p.answer(reads()[1], 200, streamOf('t2', [modelRow('x-model', 'A model answer.')]));
  await settle();
  same(movedNote(p, 'answer'), { say: MOVED, label: 'The answer now', now: 'A model answer.', buttons: ['Save my text', 'Drop my text'] }, 'the page says that the example changed, and shows its new text under the editor');
  same([p.held(editor), p.listed()], [typing, ['f1 To check Not saved']], 'the words are still there, and the row says they are not saved');
  editor.fire('keydown', { key: 'Enter', metaKey: true });
  p.box.focus();
  await settle();
  same(edits().length, 1, 'neither the key nor a click away sends the words over the new text');
  press(p.need('editor:over:answer'));
  await settle();
  same(edits()[1].body, { by: 'id-2', id: 'x-model', family: 'f1', title: 'f1', input: 'Question of f1', answer: 'Answer of f1. More.', points: [] },
    'the second save, which the expert asked for, is a new edit against the new text');
  p.reads.push(studioOf({ stream: 't3' }));
  p.answer(edits()[1], 409, { say: MOVED });
  await settle();
  p.answer(reads()[2], 200, streamOf('t3', [modelRow('x-model-2', 'A second model answer.')]));
  await settle();
  same([movedNote(p, 'answer').now, editor.value, p.active() === editor], ['A second model answer.', 'Answer of f1. More.', true], 'an example that changed once more is shown again, and the words stay, with the focus in them');
});

check('Drop my text and Esc give the typed words up, and an editor with nothing typed marks nothing and saves nothing', async () => {
  const p = streamPage();
  await p.start([row('f1'), row('f2')]);
  const edits = () => p.to('/api/studio/edit');
  p.need('edit:answer').click();
  await lands(p, [modelRow('x-m1', 'Model answer one.'), row('f2')], 't2');
  same([movedNote(p, 'answer').now, p.listed()], ['Model answer one.', ['f1 To check', 'f2 To check']], 'an editor with nothing typed: the new text shows, and the row is not marked as not saved');
  p.need('editor:answer').type(' Mine.');
  same(p.listed(), ['f1 To check Not saved', 'f2 To check'], 'the row is marked as soon as words are typed');
  press(p.need('editor:drop:answer'));
  await settle();
  same([edits().length, p.find('editor:answer'), p.field('answer')], [0, null, 'Model answer one.'], 'Drop my text closes the editor, sends nothing and shows the new text');
  same(p.active() === p.need('edit:answer'), true, 'the focus goes to the text, and is not lost with the button that went');

  p.need('edit:answer').click();
  const editor = p.need('editor:answer');
  same(editor.value, 'Model answer one.', 'an editor opened after the change holds the new text');
  editor.type(' Mine.');
  await lands(p, [modelRow('x-m2', 'Model answer two.'), row('f2')], 't3');
  editor.fire('keydown', { key: 'Escape' });
  await settle();
  same([edits().length, p.find('editor:answer'), p.field('answer')], [0, null, 'Model answer two.'], 'Esc does the same');

  p.need('edit:answer').click();
  await lands(p, [modelRow('x-m3', 'Model answer three.'), row('f2')], 't4');
  p.box.focus();
  await settle();
  same([edits().length, p.find('editor:answer')], [0, null], 'an editor with nothing typed closes on a click away, and sends nothing');
});

check('two fields of one example edited in a row: the second goes on the text the first left, and not on a text a model wrote in between', async () => {
  const p = streamPage();
  await p.start([row('f1')]);
  const edits = () => p.to('/api/studio/edit');
  const open = () => {
    p.need('edit:title').click();
    p.need('editor:title').type(' T');
    // Opening the answer takes the focus from the title, which saves it.
    p.need('edit:answer').click();
    p.need('editor:answer').type(' A');
  };
  open();
  await settle();
  same(edits()[0].body, { by: 'id-1', id: 'x-f1', family: 'f1', title: 'f1 T', input: 'Question of f1', answer: 'Answer of f1.', points: [] }, 'the title is saved when the answer opens');
  const titled = row('f1', 'kept', { id: 'x-2', example: example('f1 T', { key: 'case:x-2', input: 'Question of f1', answer: 'Answer of f1.' }) });
  p.answer(edits()[0], 200, { receipt: { seq: 2 }, stream: streamOf('t2', [titled]) });
  await settle();
  same(movedNote(p, 'answer'), null, 'the answer editor goes on with the example as the title edit left it: that is the text the expert saw');
  p.box.focus();
  await settle();
  same(edits()[1].body, { by: 'id-2', id: 'x-2', family: 'f1', title: 'f1 T', input: 'Question of f1', answer: 'Answer of f1. A', points: [] }, 'the answer is saved on the example with the new title');
  p.answer(edits()[1], 200, { receipt: { seq: 3 }, stream: streamOf('t3', [row('f1', 'kept', { id: 'x-3', example: example('f1 T', { key: 'case:x-3', input: 'Question of f1', answer: 'Answer of f1. A' }) })]) });
  await settle();

  // The same, but the answer to the title edit shows an answer that a model wrote in between.
  open();
  await settle();
  same(edits()[2].body.id, 'x-3', 'the title edit names the example');
  const between = row('f1', 'kept', { id: 'x-9', example: example('f1 T T', { key: 'case:x-9', input: 'Question of f1', answer: 'A model answer.' }) });
  p.answer(edits()[2], 200, { receipt: { seq: 4 }, stream: streamOf('t4', [between]) });
  await settle();
  same(movedNote(p, 'answer')?.now, 'A model answer.', 'the answer editor stays on the text it opened on, and shows the new answer');
  p.box.focus();
  await settle();
  same(edits().length, 3, 'and a click away does not save over it');
});

check('an edit that waits behind another is not sent when the first one comes back with a text a model wrote', async () => {
  const p = streamPage();
  await p.start([row('f1')]);
  const edits = () => p.to('/api/studio/edit');
  p.need('edit:title').click();
  p.need('editor:title').type(' T');
  p.need('edit:answer').click();
  const editor = p.need('editor:answer');
  editor.type(' A');
  p.box.focus();
  await settle();
  same(edits().length, 1, 'the answer edit waits for the title edit');
  const between = row('f1', 'kept', { id: 'x-9', example: example('f1 T', { key: 'case:x-9', input: 'Question of f1', answer: 'A model answer.' }) });
  p.answer(edits()[0], 200, { receipt: { seq: 2 }, stream: streamOf('t2', [between]) });
  await settle();
  same([edits().length, p.find('editor:answer') === editor, editor.value, p.held(editor).read_only], [1, true, 'Answer of f1. A', false], 'the answer edit is not sent, and its editor is open with the words');
  same(movedNote(p, 'answer')?.now, 'A model answer.', 'the page shows the answer the example has now');
});

check('a second field left while the page reads the set after the first save is saved too, on the text that save left', async () => {
  const p = streamPage();
  await p.start([row('f1')]);
  const edits = () => p.to('/api/studio/edit');
  let read;
  p.reading = new Promise((done) => (read = done));
  p.need('edit:title').click();
  p.need('editor:title').type(' T');
  p.need('edit:answer').click();
  const editor = p.need('editor:answer');
  editor.type(' A');
  await settle();
  const titled = row('f1', 'kept', { id: 'x-2', example: example('f1 T', { key: 'case:x-2', input: 'Question of f1', answer: 'Answer of f1.' }) });
  p.answer(edits()[0], 200, { receipt: { seq: 2 }, stream: streamOf('t2', [titled]) });
  await settle();
  same([p.seen.landed, p.find('editor:title'), p.field('title'), movedNote(p, 'answer'), p.held(editor)], [[{ seq: 2 }], null, 'f1 T', null, { on_page: true, focus: true, value: 'Answer of f1. A', caret: [15, 15], read_only: false }],
    'while the page still reads the set, the saved title shows, and the answer editor goes on with it: the words, the caret and the focus');
  p.box.focus();
  await settle();
  same([edits().length, p.find('editor:answer') === editor, p.held(editor).read_only, movedNote(p, 'answer')], [1, true, true, null], 'the answer is on its way: it waits for that read, with no note that the example changed');
  read();
  await settle();
  same(edits()[1]?.body, { by: 'id-2', id: 'x-2', family: 'f1', title: 'f1 T', input: 'Question of f1', answer: 'Answer of f1. A', points: [] }, 'the answer typed during the read is saved, on the example with the new title');
  p.answer(edits()[1], 200, { receipt: { seq: 3 }, stream: streamOf('t3', [row('f1', 'kept', { id: 'x-3', example: example('f1 T', { key: 'case:x-3', input: 'Question of f1', answer: 'Answer of f1. A' }) })]) });
  await settle();
  same([p.find('editor:answer'), p.field('answer'), p.listed()], [null, 'Answer of f1. A', ['f1 T Kept']], 'and then the row is saved');

  // The same save while one instruction is on its way and a second waits behind it. The answer to the save
  // lists the first, so the second goes out, and the page is drawn for it before the save is done.
  const q = streamPage();
  await q.start([row('f1')]);
  for (const words of ['First', 'Second']) {
    q.box.type(words);
    q.box.fire('keydown', { key: 'Enter' });
  }
  q.need('edit:title').click();
  q.need('editor:title').type(' T');
  q.need('edit:answer').click();
  q.need('editor:answer').type(' A');
  await settle();
  q.dom.scrolls.length = 0;
  q.answer(q.to('/api/studio/edit')[0], 200, { receipt: { seq: 2 }, stream: streamOf('t2', [titled], { said: [saidOf('id-1', 'queued', { text: 'First' })] }) });
  await settle();
  same([q.to('/api/studio/say').map((call) => call.body.text), paneMoves(q), movedNote(q, 'answer')], [['First', 'Second'], [], null],
    'no draw in between shows the answer editor a note that the example changed, so the pane does not jump to one');
});

check('Save my text on one field leaves another open field of the same example as it is', async () => {
  const p = streamPage();
  await p.start([row('f1'), row('f2')]);
  const edits = () => p.to('/api/studio/edit');
  p.need('edit:title').click();
  p.need('editor:title').type(' T');
  await lands(p, [modelRow('x-model', 'A model answer.'), row('f2')], 't2');
  // Opening the answer takes the focus from the title. The title is not saved: its example changed.
  p.need('edit:answer').click();
  same(p.need('editor:answer').value, 'A model answer.', 'an editor that opens now holds the new answer');
  await lands(p, [modelRow('x-model-2', 'A second model answer.'), row('f2')], 't3');
  p.need('editor:answer').type(' A');
  p.need('editor:over:title').click();
  await settle();
  same(edits()[0].body, { by: 'id-1', id: 'x-model-2', family: 'f1', title: 'f1 T', input: 'Question of f1', answer: 'A second model answer.', points: [] }, 'Save my text on the title');
  const saved = row('f1', 'kept', { id: 'x-3', example: example('f1 T', { key: 'case:x-3', input: 'Question of f1', answer: 'A second model answer.' }) });
  p.answer(edits()[0], 200, { receipt: { seq: 3 }, stream: streamOf('t4', [saved, row('f2')]) });
  await settle();
  same([p.find('editor:title'), movedNote(p, 'answer')?.now, p.need('editor:answer').value], [null, 'A second model answer.', 'A model answer. A'],
    'the answer editor opened on an older text, so it still shows what the example holds now, and keeps its words');
  p.box.focus();
  await settle();
  same(edits().length, 1, 'and a click away does not save it');
});

const lostAlert = (p) => classed(p.main, 'error').filter((one) => one.attrs.role === 'alert' && p.find('stream:retry') && one.contains(p.find('stream:retry')))[0] ?? null;
const LOST = 'The app does not answer. The page keeps trying. What you typed is still here.';

check('when the rows cannot be read the page waits before it asks again, each time longer up to a few seconds, and says once that it lost the server', async () => {
  const p = streamPage();
  await p.start([row('f1')]);
  const reads = () => p.to('/api/studio/stream');
  p.box.type('Words in the box');
  p.hand(studioOf({ stream: 't2' }));
  await settle();
  reads()[1].fail(new Error('no answer'));
  await settle();
  await settle();
  same([reads().length, p.dom.timers.size, p.dom.waits.at(-1)], [2, 1, 1000], 'after a read that failed nothing is sent at once: one timer waits a second');
  const alert = lostAlert(p);
  same(alert?.children[0].textContent, LOST, 'the page says that it lost the server and keeps trying');
  const waited = [];
  // The studio view comes and names the same rows, and the rows cannot be read. Then nothing answers at all.
  for (const next of [studioOf({ stream: 't2' }), 'down', 'down', 'down']) {
    p.reads.push(next);
    await p.dom.tick();
    if (next !== 'down') {
      reads().at(-1).fail(new Error('no answer'));
      await settle();
    }
    waited.push(p.dom.waits.at(-1));
    same(p.dom.timers.size, 1, 'one timer waits, however many reads failed');
  }
  same(waited, [2000, 4000, 5000, 5000], 'each pause is longer than the one before, up to five seconds');
  same([reads().length, p.seen.reads], [3, 4], 'one request for each turn of the timer: the rows were asked for once more, the view four times');
  same([lostAlert(p) === alert, p.box.value], [true, 'Words in the box'], 'the sentence is said once: it is not drawn again while the server stays away. The box keeps its words');

  // A view from before the trouble comes in late. It is no sign that the server is back.
  p.hand(studioOf());
  same([p.dom.timers.size, lostAlert(p) === alert], [1, true], 'an older view does not end the asking');

  // Try now asks at once. The server is back: the view comes, and the rows it names are read.
  p.reads.push(studioOf({ stream: 't2' }));
  p.need('stream:retry').click();
  await settle();
  same(p.seen.reads, 5, 'Try now asks at once');
  p.answer(reads().at(-1), 200, streamOf('t2', [row('f1'), row('f2')]));
  await settle();
  same([lostAlert(p), p.listed(), p.dom.timers.size], [null, ['f1 To check', 'f2 To check'], 0], 'when the server answers the sentence goes, the rows are new, and nothing is asked while nothing works');

  // An example that was opened while the server was away could not be read. It is read when the server is back.
  p.cardDown = true;
  p.need('row:f2').click();
  await settle();
  same([p.find('judge:keep'), Boolean(p.find('card:retry'))], [null, true], 'an example whose card got no answer says so');
  p.reads.push('down');
  p.hand(studioOf({ working: 1, stream: 't2' }));
  await p.dom.tick();
  p.cardDown = false;
  p.reads.push(studioOf({ stream: 't2' }));
  await p.dom.tick();
  await settle();
  same([p.need('judge:keep').textContent, lostAlert(p)], ['Keep case:x-f2', null], 'the open example is read again without a click');
});

check('after an instruction was taken the page asks until a fresh view says that no work is left, also when the read after it fails', async () => {
  const p = streamPage();
  await p.start([row('f1')]);
  same(p.dom.timers.size, 0, 'reads planned while nothing works');
  p.box.type('Make this harder');
  p.box.fire('keydown', { key: 'Enter' });
  await settle();
  // The server takes the instruction, and the read of the studio view that follows gets no answer.
  p.reads.push('down');
  const working = [row('f1', 'check', { working: ['id-1'] })];
  p.answer(p.to('/api/studio/say')[0], 202, streamOf('t2', working, { said: [saidOf('id-1', 'queued')] }));
  await settle();
  same([p.seen.reads, p.dom.timers.size], [1, 1], 'the page asked for the view, got no answer, and plans to ask again');
  // A view that was asked for before the instruction says that nothing works. The page goes on asking.
  p.hand(studioOf());
  same(p.dom.timers.size, 1, 'a view from before the instruction does not stop the asking');
  p.reads.push(studioOf({ working: 1, stream: 't2' }));
  await p.dom.tick();
  same([lostAlert(p), p.dom.timers.size, p.dom.waits.at(-1)], [null, 1, 1000], 'the server is back and the model works: the page asks once a second');
  p.reads.push(studioOf({ stream: 't2' }));
  await p.dom.tick();
  same(p.dom.timers.size, 0, 'a fresh view that says no work is left ends the asking');
});

check('an instruction is kept until the server has it: stored before the box is emptied, sent again after a reload under its id, gone once the server took it', async () => {
  const store = new Map();
  const kept = () => JSON.parse(store.get('evalstudio:stream:/p/a'));
  // Every state of the store while the page writes it.
  const written = [];
  const set = store.set.bind(store);
  store.set = (key, value) => (written.push(JSON.parse(value)), set(key, value));
  const alpha = { id: 'id-1', text: 'rewrite: alpha', scope: 'one', target: 'x-f1' };
  const first = streamPage({ store });
  await first.start([row('f1')]);
  first.box.type('rewrite: alpha');
  written.length = 0;
  first.box.fire('keydown', { key: 'Enter' });
  await settle();
  same([written[0].draft, written[0].outbox], ['rewrite: alpha', [alpha]], 'the instruction is stored first, while the box still holds its words');
  same(written.every((state) => state.draft === 'rewrite: alpha' || state.outbox.some((say) => say.text === 'rewrite: alpha')), true, 'at no time are the words in neither place: the box or the stored outbox');
  same([kept().draft, kept().outbox], ['', [alpha]], 'the instruction is stored with its id, its words, its scope and its example');
  same(first.to('/api/studio/say').map((call) => call.body), [alpha], 'and it is sent');

  // The request never got an answer, and the page is opened again. The server does not list the instruction.
  const again = streamPage({ store, ids: 10 });
  await again.start([row('f1')]);
  same(again.to('/api/studio/say').map((call) => call.body), [alpha], 'after a reload it is sent again, under the same id');
  const line = () => classed(again.main, 'stream-item').map((item) => classed(item, 'stream-said-line')[0].children.map(text).filter(Boolean).join(' | '));
  same(line(), ['rewrite: alpha | Sending…'], 'and its line says so');
  // The server lists only its newest instructions, so the answer need not list this one.
  again.answer(again.to('/api/studio/say')[0], 202, streamOf('t2', [row('f1')]));
  await settle();
  same([kept().outbox, line()], [[], []], 'it leaves the store and the strip when the server took it');

  // A page that opens on a store that still holds it, while the server already lists it, does not send it.
  store.set('evalstudio:stream:/p/a', JSON.stringify({ outbox: [alpha, { id: 'no words' }, 'not an instruction'] }));
  const third = streamPage({ store, ids: 20 });
  await third.start([row('f1')], { said: [saidOf('id-1', 'running', { text: 'rewrite: alpha' })] });
  same([third.to('/api/studio/say').length, kept().outbox], [0, []], 'an instruction the server lists is not sent again, and leaves the store');
});

check('instructions reach the server in the order typed: each waits until the one before it was taken', async () => {
  const p = streamPage();
  await p.start([row('f1')]);
  const says = () => p.to('/api/studio/say');
  const sent = () => says().map((call) => call.body.text);
  const lines = () => classed(p.main, 'stream-item').map((item) => classed(item, 'stream-said-line')[0].children.map(text).filter(Boolean).join(' | '));
  for (const words of ['rewrite: alpha', 'append: beta', 'then: gamma']) {
    p.box.type(words);
    p.box.fire('keydown', { key: 'Enter' });
  }
  await settle();
  same(sent(), ['rewrite: alpha'], 'only the first is on its way');
  same(lines(), ['then: gamma | Waiting to be sent.', 'append: beta | Waiting to be sent.', 'rewrite: alpha | Sending…'], 'each line says where its instruction is, newest first');
  const typed = { 'id-1': 'rewrite: alpha', 'id-2': 'append: beta', 'id-3': 'then: gamma' };
  const queued = (...ids) => ids.map((id) => saidOf(id, 'queued', { text: typed[id] }));
  p.answer(says()[0], 202, streamOf('t2', [row('f1')], { said: queued('id-1') }));
  await settle();
  same(sent(), ['rewrite: alpha', 'append: beta'], 'the second goes when the server took the first');

  // The server refuses the second. It waits for the expert, and the third goes on.
  p.answer(says()[1], 409, { say: 'The app was started without a model command.' });
  await settle();
  same(sent(), ['rewrite: alpha', 'append: beta', 'then: gamma'], 'an instruction the server refused does not hold up the ones after it');
  same(lines().filter((one) => one.startsWith('append')), ['append: beta | Not sent. | Try again Dismiss'], 'the refused one says so, and can be sent again or dismissed');
  same(classed(p.main, 'stream-said-why').map((one) => one.textContent), ['The app was started without a model command.'], 'with the sentence of the server');

  // The third gets no answer at all. It stays, the page says that the server is away, and it goes out again
  // under the same id when the server is back.
  says()[2].fail(new Error('no answer'));
  await settle();
  same([lines().filter((one) => one.startsWith('then')), lostAlert(p)?.children[0].textContent, p.dom.timers.size], [['then: gamma | Not sent yet. | Dismiss'], LOST, 1], 'an instruction with no answer waits for the server');
  same(says().length, 3, 'it is not sent again at once');
  p.reads.push(studioOf({ stream: 't2' }));
  await p.dom.tick();
  same([says().length, says()[3].body], [4, { id: 'id-3', text: 'then: gamma', scope: 'one', target: 'x-f1' }], 'when the server answers again it is sent again as it was');
  p.answer(says()[3], 202, streamOf('t3', [row('f1')], { said: queued('id-1', 'id-3') }));
  await settle();

  p.need('outbox:again:id-2').click();
  await settle();
  same(says()[4].body, { id: 'id-2', text: 'append: beta', scope: 'one', target: 'x-f1' }, 'Try again sends the refused one again');
  p.answer(says()[4], 409, { say: 'The app was started without a model command.' });
  await settle();
  p.need('outbox:drop:id-2').click();
  await settle();
  same([lines().some((one) => one.startsWith('append')), p.box.value], [false, 'append: beta'], 'Dismiss takes the line away and puts its words back into the empty box');
});

check('the strip shows the instruction that ended last, which a slow one typed earlier can be', async () => {
  const { stripOf } = streamPage().words;
  const ids = (list) => list.map((one) => one.id);
  const slow = saidOf('slow', 'landed', { text: 'Make them all harder', scope: 'all', target: null, family: null, changed: 3, skipped: 1, say: 'Went through the set.', at: '2026-01-01T00:00:00Z', ended: '2026-01-01T00:00:09Z' });
  const quick = saidOf('quick', 'answered', { text: 'Why is this here?', say: 'It tests one rule.', at: '2026-01-01T00:00:01Z', ended: '2026-01-01T00:00:03Z' });
  const works = saidOf('works', 'running', { text: 'Tie it to the agreement', at: '2026-01-01T00:00:02Z', ended: null });
  const told = stripOf([slow, quick, works]);
  same([ids(told.now), told.last.id, ids(told.earlier)], [['works', 'slow'], 'slow', ['quick']], 'the one that ended last is shown though it was typed first, and the other is earlier');
  same(stripOf([quick, slow]).last.id, 'slow', 'the same when it is listed after');
  const older = { ...slow, ended: '2026-01-01T00:00:02Z' };
  same([stripOf([older, quick]).last.id, ids(stripOf([older, quick]).earlier)], ['quick', ['slow']], 'one that ended before the other is earlier');
  same(stripOf([{ ...slow, ended: null }, { ...quick, ended: undefined }]).last.id, 'quick', 'with no time on either, the one listed last counts as the newest');
  same(stripOf([quick, { ...slow, ended: null }]).last.id, 'quick', 'one that carries its time counts as later than one that carries none');

  const p = streamPage();
  await p.start([row('f1')], { said: [slow, quick, works] });
  const strip = classed(p.main, 'stream-activity')[0];
  const lines = classed(strip, 'stream-item').map((line) => classed(line, 'stream-said-line')[0].children.map(text).filter(Boolean).join(' | '));
  same(lines, ['Tie it to the agreement | on f1 | Working. | Stop', 'Make them all harder | on the whole set | Done. 3 examples changed.'], 'the strip: what works, then the one that ended last');
  same(classed(strip, 'stream-said-more').map((one) => one.textContent), ['Went through the set. 1 example was skipped because it was changed or judged meanwhile.'], 'with what the model said and its notes');
  same(classed(p.main, 'sr-only').at(-1).textContent, 'Your instruction “Make them all harder”. Done. 3 examples changed. 1 example was skipped because it was changed or judged meanwhile.', 'and it is the one a screen reader hears');
});

check('tag boxes with no room beside the two buttons open from one button, and share the row when they fit', async () => {
  // The bar as the workbench page draws it: two buttons, then the tag boxes. `wrapped` is where a browser
  // would put the boxes: under the buttons, or beside them.
  let wrapped = true;
  const judge = (card, document) => {
    const el = (tag, name, fid) => {
      const node = document.createElement(tag);
      node.className = name;
      if (fid) node.setAttribute('data-fid', fid);
      return node;
    };
    const [bar, keep, out, fields, select] = [el('div', 'call-bar'), el('button', 'btn call', 'judge:keep'), el('button', 'btn call', 'judge:out'), el('div', 'fields'), el('select', '', 'judge:field')];
    Object.assign(keep, { offsetTop: 6, offsetHeight: 34 });
    fields.offsetTop = wrapped ? 48 : 8;
    fields.append(select);
    bar.append(keep, out, fields);
    return { under: null, bar };
  };
  const p = streamPage({ judge });
  await p.start([row('f1'), row('f2')]);
  const bar = classed(p.main, 'stream-judge')[0];
  const order = () => classed(p.main, 'call-bar')[0].children.map((one) => one.dataset.fid ?? one.className);
  same([bar.className, order(), p.need('judge:tags').attrs['aria-expanded']], ['stream-judge stream-judge-tight', ['judge:keep', 'judge:out', 'judge:tags', 'fields'], 'false'],
    'the boxes would wrap: one button stands in for them, after Keep and Leave out');
  same(p.need('judge:tags').textContent, 'Correct a tag', 'what the button says');
  p.need('judge:tags').click();
  same([bar.className, p.need('judge:tags').attrs['aria-expanded'], p.active() === p.find('judge:field')], ['stream-judge stream-judge-tight stream-judge-tags', 'true', true],
    'one click opens the boxes, with the focus in the first');
  p.hand(studioOf());
  p.stream.show(p.main);
  same([bar.className, p.active() === p.find('judge:field')], ['stream-judge stream-judge-tight stream-judge-tags', true], 'a read and a redraw leave the open boxes and the focus as they are');
  p.need('judge:tags').click();
  same([bar.className, p.need('judge:tags').attrs['aria-expanded']], ['stream-judge stream-judge-tight', 'false'], 'a second click closes them');

  p.need('judge:tags').click();
  wrapped = false;
  p.need('row:f2').click();
  await settle();
  same([bar.className, order(), p.find('judge:tags')], ['stream-judge', ['judge:keep', 'judge:out', 'fields'], null], 'the boxes fit beside the buttons: they stay in the row, and there is no button for them');
  classed(p.main, 'fields')[0].offsetTop = 48;
  p.dom.window.resize();
  same([bar.className, p.need('judge:tags').attrs['aria-expanded']], ['stream-judge stream-judge-tight', 'false'], 'a narrower window takes their room: the button is back, and the boxes are closed');
});

// ---- fix round 3: the note under an editor, and the outbox

// Two examples that read the same in their title, and a rewrite of the answer of one by a model.
const twin = (family, more = {}) => row(family, 'check', { example: example(family, { title: 'Twin' }), ...more });
const twinModel = (family, n = 1) => twin(family, { id: `x-${family}-m${n}`, example: example(family, { title: 'Twin', answer: `Model answer ${n} of ${family}.` }), changed: rewritten('s1', example(family, { title: 'Twin' })) });

check('the buttons of the note act on the editor that is on screen, also when another example showed the same note before', async () => {
  const p = streamPage();
  await p.start([twin('f1'), twin('f2')]);
  const edits = () => p.to('/api/studio/edit').map((call) => call.body);
  const to = async (family) => {
    p.need(`row:${family}`).click();
    await settle();
  };
  const draft = (words) => {
    p.need('edit:title').click();
    p.need('editor:title').type(words);
  };
  draft(' of A');
  await lands(p, [twinModel('f1'), twin('f2')], 't2');
  await to('f2');
  draft(' of B');
  await lands(p, [twinModel('f1'), twinModel('f2')], 't3');
  const note = movedNote(p, 'title');
  // Back on the first example. Its note reads word for word as the note of the second one did.
  await to('f1');
  same([p.need('editor:title').value, movedNote(p, 'title')], ['Twin of A', note], 'the first example is open with its own words, under a note that reads the same');
  press(p.need('editor:drop:title'));
  await settle();
  same([Boolean(p.find('editor:title')), p.listed()], [false, ['Twin To check', 'Twin To check Not saved']], 'Drop my text drops the words of the example on screen, and the words typed on the other example stay');

  // The other way round, with the button that saves.
  draft(' again');
  await lands(p, [twinModel('f1', 2), twinModel('f2')], 't4');
  await to('f2');
  same([p.need('editor:title').value, movedNote(p, 'title')], ['Twin of B', note], 'the second example is open with its own words, under a note that reads the same');
  press(p.need('editor:over:title'));
  await settle();
  same(edits(), [{ by: 'id-1', id: 'x-f2-m1', family: 'f2', title: 'Twin of B', input: 'Question of f2', answer: 'Model answer 1 of f2.', points: [] }], 'Save my text sends the words of the example on screen, against that example');
});

check('a change of the title under an open answer editor is a conflict, though the example keeps its id', async () => {
  const p = streamPage();
  await p.start([row('f1'), row('f2')]);
  const edits = () => p.to('/api/studio/edit').map((call) => call.body);
  // The id of an example does not cover its title, so a new title leaves the id as it was.
  const titled = (title, more = {}) => row('f1', 'check', { example: example('f1', { title, ...more }), changed: rewritten('s1', example('f1')) });
  p.need('edit:answer').click();
  const editor = p.need('editor:answer');
  editor.type(' Typed.');
  await lands(p, [titled('First'), row('f2')], 't2');
  await lands(p, [titled('Second'), row('f2')], 't3');
  same(movedNote(p, 'answer'), { say: MOVED, label: 'The answer now', now: 'Answer of f1.', buttons: ['Save my text', 'Drop my text'] }, 'the page says that the example changed under the editor');
  p.box.focus();
  await settle();
  same([edits(), p.find('editor:answer') === editor, editor.value], [[], true, 'Answer of f1. Typed.'], 'a click away saves nothing: the old title would go over the new one. The words stay');
  same(p.listed(), ['Second To check Not saved', 'f2 To check'], 'and the row says that they are not saved');
  press(p.need('editor:over:answer'));
  await settle();
  same(edits(), [{ by: 'id-1', id: 'x-f1', family: 'f1', title: 'Second', input: 'Question of f1', answer: 'Answer of f1. Typed.', points: [] }], 'Save my text sends the words with the title the example has now');
  p.answer(p.to('/api/studio/edit')[0], 200, { receipt: { seq: 4 }, stream: streamOf('t4', [row('f1', 'kept', { id: 'x-4', example: example('f1', { key: 'case:x-4', title: 'Second', answer: 'Answer of f1. Typed.' }) }), row('f2')]) });
  await settle();
  same(Boolean(p.find('editor:answer')), false, 'the save closes the editor');

  // An editor that opened before the title changed does not move on with the save of another field: that
  // save went on a text this editor never showed.
  const q = streamPage();
  await q.start([row('f1')]);
  const sent = () => q.to('/api/studio/edit');
  q.need('edit:title').click();
  q.need('editor:title').type(' T');
  await lands(q, [titled('Second')], 't2');
  q.need('edit:answer').click();
  q.need('editor:answer').type(' A');
  q.need('editor:answer').fire('keydown', { key: 'Enter', metaKey: true });
  await settle();
  same(sent().map((call) => call.body), [{ by: 'id-1', id: 'x-f1', family: 'f1', title: 'Second', input: 'Question of f1', answer: 'Answer of f1. A', points: [] }], 'the answer is saved on the example with the new title');
  q.answer(sent()[0], 200, { receipt: { seq: 3 }, stream: streamOf('t3', [row('f1', 'kept', { id: 'x-3', example: example('f1', { key: 'case:x-3', title: 'Second', answer: 'Answer of f1. A' }) })]) });
  await settle();
  same([movedNote(q, 'title')?.now, q.need('editor:title').value], ['Second', 'f1 T'], 'the title editor still says that the example changed, and keeps its words');
  q.box.focus();
  await settle();
  same(sent().length, 1, 'and a click away does not save its old title over the new one');
});

// What moved a pane: the line of a note that was asked into view, and the pane of the open example set to its top.
const paneMoves = (p) => p.dom.scrolls.map((one) => (one.how ? `${one.el.className} into view ${JSON.stringify(one.how)}` : `${one.el.className} to ${one.top}`)).filter((one) => !one.startsWith('stream-activity'));

check('the note under an editor is brought into view once when it appears, and no later draw moves the pane', async () => {
  const p = streamPage();
  await p.start([row('f1'), row('f2')]);
  const reads = () => p.to('/api/studio/stream');
  const NOTE = 'stream-moved-top into view {"block":"nearest"}';
  p.need('edit:answer').click();
  const editor = p.need('editor:answer');
  editor.type(' Typed.');
  editor.setSelectionRange(2, 4);
  const typing = p.held(editor);
  p.dom.scrolls.length = 0;
  await lands(p, [modelRow('x-m1', 'Model answer one.'), row('f2')], 't2');
  same(paneMoves(p), [NOTE], 'the note came: its line is asked into view, no further than it needs');
  const line = p.dom.scrolls[0].el;
  same([line.textContent, p.main.contains(line)], [`${MOVED}Save my textDrop my text`, true], 'the line is the sentence with the two buttons, on the page');
  same(p.held(editor), typing, 'the words, the caret and the focus stay as they are');
  // The next reads, a view that says the model works on another example, and more words typed.
  p.hand(studioOf({ stream: 't2' }));
  p.hand(studioOf({ working: 1, stream: 't2' }));
  p.reads.push(studioOf({ stream: 't2' }));
  await p.dom.tick();
  editor.type('x');
  p.stream.show(p.main);
  await settle();
  same(paneMoves(p), [NOTE], 'no later read and no later draw moves the pane again');

  // Save my text is refused because the example changed once more. That is a new note, and it is shown once.
  press(p.need('editor:over:answer'));
  await settle();
  p.reads.push(studioOf({ stream: 't3' }));
  p.answer(p.to('/api/studio/edit')[0], 409, { say: MOVED });
  await settle();
  p.answer(reads().at(-1), 200, streamOf('t3', [modelRow('x-m2', 'Model answer two.'), row('f2')]));
  await settle();
  same([movedNote(p, 'answer')?.now, paneMoves(p)], ['Model answer two.', [NOTE, NOTE]], 'a note that comes again after a refused save is brought into view once more');
  p.hand(studioOf({ stream: 't3' }));
  await settle();
  same(paneMoves(p).length, 2, 'and not again after that');

  // The example changes while another one is open. Its note shows when the expert opens it: the pane starts
  // at its top, and then the note is brought into view.
  const q = streamPage();
  await q.start([row('f1'), row('f2')]);
  q.need('edit:answer').click();
  q.need('editor:answer').type(' Typed.');
  q.need('row:f2').click();
  await settle();
  q.dom.scrolls.length = 0;
  await lands(q, [modelRow('x-m1', 'Model answer one.'), row('f2')], 't2');
  same(paneMoves(q), [], 'a note that is not on screen moves nothing');
  q.need('row:f1').click();
  await settle();
  const OPENED = ['stream-read to 0', NOTE];
  same(paneMoves(q), OPENED, 'when its example opens, the pane goes to its top first and the note is then brought into view');
  q.need('row:f2').click();
  await settle();
  same(paneMoves(q), [...OPENED, 'stream-read to 0'], 'an example with no note opens at its top');
  q.need('row:f1').click();
  await settle();
  same(paneMoves(q), [...OPENED, 'stream-read to 0', ...OPENED], 'the example with the note is opened again: its note is brought into view again');
  q.hand(studioOf({ stream: 't2' }));
  q.stream.show(q.main);
  same(paneMoves(q).length, 5, 'a read and a draw of the page that is already shown move nothing');
  // The expert looks at the Policy screen and comes back. The pane left the page, and a browser shows it at its top again.
  q.main.replaceChildren();
  q.stream.show(q.main);
  same(paneMoves(q).slice(5), [NOTE], 'when the page comes back from another screen, the note is brought into view again');
});

// The lines of the strip over the box: for each instruction its words, where it is, and its buttons.
const stripLines = (p) => classed(p.main, 'stream-item').map((item) => classed(item, 'stream-said-line')[0].children.map(text).filter(Boolean).join(' | '));
const NO_MODEL = 'The app was started without a model command.';

check('an instruction the server refused stays refused across a reload, and Try again waits for the one that is on its way', async () => {
  const store = new Map();
  const kept = () => JSON.parse(store.get('evalstudio:stream:/p/a'));
  const alpha = { id: 'id-1', text: 'rewrite: alpha', scope: 'one', target: 'x-f1' };
  const beta = { id: 'id-11', text: 'append: beta', scope: 'one', target: 'x-f1' };
  const first = streamPage({ store });
  await first.start([row('f1')]);
  first.box.type('rewrite: alpha');
  first.box.fire('keydown', { key: 'Enter' });
  await settle();
  first.answer(first.to('/api/studio/say')[0], 409, { say: NO_MODEL });
  await settle();
  same(kept().outbox, [{ ...alpha, refused: NO_MODEL }], 'the stored instruction says that the server refused it, and why');

  // The page is opened again.
  const p = streamPage({ store, ids: 10 });
  await p.start([row('f1')]);
  const says = () => p.to('/api/studio/say');
  same(says().length, 0, 'after a reload the page does not send a refused instruction by itself');
  same([stripLines(p), classed(p.main, 'stream-said-why').map((one) => one.textContent)], [['rewrite: alpha | Not sent. | Try again Dismiss'], [NO_MODEL]],
    'its line still says that it was not sent, with the sentence of the server and the two buttons');

  // A second instruction is on its way when the expert asks for the first one again.
  p.box.type('append: beta');
  p.box.fire('keydown', { key: 'Enter' });
  await settle();
  same(says().map((call) => call.body), [beta], 'an instruction typed now goes out, and the refused one stays where it is');
  p.need('outbox:again:id-1').click();
  await settle();
  same([says().length, stripLines(p)], [1, ['append: beta | Sending…', 'rewrite: alpha | Waiting to be sent.']], 'Try again while another instruction is on its way sends nothing yet: it waits its turn');
  same(kept().outbox, [alpha, beta], 'and the store no longer holds it as refused, so a reload now would send it');
  p.answer(says()[0], 202, streamOf('t2', [row('f1')], { said: [saidOf('id-11', 'queued', { text: 'append: beta' })] }));
  await settle();
  same(says().slice(1).map((call) => call.body), [alpha], 'when the server has answered the other one, it goes out under the id it had');
});

check('an instruction the server took with an answer that cannot be read is not shown as refused, and the next read of the rows settles it', async () => {
  const store = new Map();
  const kept = () => JSON.parse(store.get('evalstudio:stream:/p/a'));
  const p = streamPage({ store });
  await p.start([row('f1')]);
  const says = () => p.to('/api/studio/say');
  const reads = () => p.to('/api/studio/stream');
  const send = async (words) => {
    p.box.type(words);
    p.box.fire('keydown', { key: 'Enter' });
    await settle();
  };
  await send('rewrite: alpha');
  // The server took it and answered 202. The body of the answer was cut off on its way.
  p.answer(says()[0], 202, null);
  await settle();
  same(stripLines(p), ['rewrite: alpha | Not sent yet. | Dismiss'], 'the line does not say that the server refused it');
  same([kept().outbox.map((say) => say.id), says().length, p.dom.timers.size], [['id-1'], 1, 1], 'it stays stored, it is not sent again at once, and one timer asks the app again');
  // The view comes and names new rows. They list the instruction.
  p.reads.push(studioOf({ working: 1, stream: 't2' }));
  await p.dom.tick();
  p.answer(reads().at(-1), 200, streamOf('t2', [row('f1', 'check', { working: ['id-1'] })], { said: [saidOf('id-1', 'running', { text: 'rewrite: alpha' })] }));
  await settle();
  same([kept().outbox, says().length, lostAlert(p)], [[], 1, null], 'the rows list it, so it leaves the outbox and is not sent a second time');

  // The same answer for an instruction the server does not have after all: it goes out again under its id.
  await send('append: beta');
  p.answer(says()[1], 200, null);
  await settle();
  same([says().length, p.dom.timers.size], [2, 1], 'it waits for the timer');
  p.reads.push(studioOf({ working: 1, stream: 't2' }));
  await p.dom.tick();
  same(says().slice(2).map((call) => call.body), [{ id: 'id-2', text: 'append: beta', scope: 'one', target: 'x-f1' }], 'the rows do not list it, so it is sent again as it was');
});

// ---- the whole page: the real studio-kit.js, stream.js and app.js at one address, up to the first draw.

function workbench(pathname) {
  const dom = page();
  for (const id of ['top', 'banner', 'main', 'drawer', 'panel', 'toast']) {
    const el = dom.document.createElement('div');
    el.setAttribute('id', id);
    dom.body.append(el);
  }
  const calls = [];
  const mounts = [];
  const context = vm.createContext({
    ...dom.globals,
    window: { addEventListener() {}, scrollTo() {} },
    location: { pathname, hash: '', replace() {} },
    history: { replaceState() {} },
    navigator: {},
    crypto: globalThis.crypto,
    URL,
    ResizeObserver: class {
      observe() {}
    },
    fetch: (path, init) => new Promise((answer, fail) => calls.push({ method: init.method, path, answer, fail })),
    mounted: (deps) => mounts.push(deps),
  });
  vm.runInContext(source('studio-kit.js'), context, { filename: 'studio-kit.js' });
  vm.runInContext(`${source('stream.js')}\n;Stream.mount = ((real) => (deps) => (mounted(deps), real(deps)))(Stream.mount);`, context, { filename: 'stream.js' });
  vm.runInContext(source('app.js'), context, { filename: 'app.js' });
  const tabs = () => classed(dom.document.getElementById('top'), 'tab');
  return {
    mounts,
    tabs: () => tabs().map((tab) => tab.textContent),
    current: () => tabs().filter((tab) => 'aria-current' in tab.attrs).map((tab) => tab.textContent),
    requests: () => calls.map((call) => `${call.method} ${call.path}`),
    streams: () => classed(dom.body, 'stream').length,
  };
}

check('the page of a mined run never mounts the stream, and its screens are Review, Dataset and Policy', async () => {
  const mined = workbench('/');
  await settle();
  same(mined.mounts.length, 0, 'streams mounted for a mined run');
  same([mined.tabs(), mined.current()], [['Review', 'Dataset', 'Policy'], ['Review']], 'the screens of a mined run, and the one that is open');
  same([mined.requests(), mined.streams()], [['GET /api/state'], 0], 'what a mined run asks for, and the streams on its page');
  const studio = workbench('/p/a/');
  await settle();
  same(studio.mounts.map((deps) => deps.base), ['/p/a'], 'streams mounted for an eval set');
  same([studio.tabs(), studio.current()], [['Examples', 'Policy'], ['Examples']], 'the screens of an eval set, and the one that is open');
  same(studio.requests(), ['GET /p/a/api/state'], 'what an eval set asks for first');
});

// ---- the whole page of an eval set with a server that answers at once: a set of two examples, judged through
// the real bar of app.js. What follows a judgement is the block "Saved. Apply this to similar examples?".

const HEALTH = { trust: 0.82, target: 0.9, ready: false, cases_in: 2, claims_in: 2, judged: 0, spot: { n: 4, yes: 4 }, missed: { n: 0, yes: 0 }, rules: 0, rule_budget: 12, special_cases: 0, contested: 0, waiting: 0, requests: 0 };

// Every receipt this server sends carries a suggestion, the receipt of an edit, a landing and an undo too. The
// studio strips those, and the page must not lean on that.
// `down` names the routes that give no answer at all, as when the app is not running. `unheard` names the routes
// that do their work and whose answer is lost on the way. `held` names the routes that wait, before they do
// their work, until the check calls `release`. `working` is how many instructions the studio view says the
// model works on. `versions` is the version history.
function studioServer(rows) {
  const srv = { seq: 1, tag: 1, rows, judged: new Map(), before: new Map(), toLand: 0, refuse: false, posts: [], down: new Set(), unheard: new Set(), held: new Set(), waiting: [], working: 0, job: null, said: [], versions: [], asked: [], studio: {}, forgotten: new Set(), sorry: '' };
  const state = () => ({
    run: 'a', spec_name: '', reviewer: 'dana', seq: srv.seq, version: 1, health: HEALTH, funnel: { episodes: 2, admitted: 2, rejected: 0 }, problems: [], rebase: null, model: null,
    facets: { case: [], claim: [{ name: 'difficulty', label: 'difficulty', values: ['easy', 'hard'], editable: true }], draft: [] },
  });
  const stream = () => streamOf(`t${srv.tag}`, srv.rows, { said: srv.said });
  const suggestion = () => ({
    id: `p-${srv.seq}`, say: 'Leave out every answer where difficulty is easy',
    change: { id: `change-p-${srv.seq}`, base: srv.seq, judgements: [], add_rules: [{ id: 'r-1', kind: 'claim', when: [{ facet: 'difficulty', values: ['easy'] }], effect: 'out', edits: {}, because: '' }], retire_rules: [], requests: [], rebase: null, export: false },
    flips: 2, cases_emptied: 1, kept_emptied: 0, cases_returned: 0, confirms: 0, exceptions: [], sample: [], revises: [],
  });
  const receipt = () => {
    srv.seq += 1;
    srv.tag += 1;
    return {
      seq: srv.seq, version: 1, suggestions: [suggestion()], contests: [], health: HEALTH, export: null,
      diff: { base: srv.seq - 1, flips: [], cases_in: [2, 2], claims_in: [2, 2], exceptions: [], orphans: [], rebase: null, rulings_met: [], dropped_rules: [], edits_dropped: [], rewritten: [], refused: null },
    };
  };
  const part = (kind, one) => {
    const key = kind === 'case' ? `case:${one.id}` : `claim:${one.id}/a`;
    const judged = srv.judged.get(key) ?? null;
    return {
      key, kind, outcome: { decision: 'in', edits: {}, by: judged ? 'judgement' : 'mined', waiting: false }, mined: { decision: 'in', why: '' }, judged,
      view: {
        heading: kind === 'case' ? one.example.title : `Answer · ${one.example.title}`, texts: kind === 'case' ? {} : { answer: one.example.answer }, links: [], input: kind === 'case' ? one.example.input : null,
        thread: kind === 'case' ? [] : [{ actor: 'Rule book', actor_kind: 'source', at: '', unit: 'page 4', anchor: '', url: null, body: 'A passage.', hunk: '' }],
      },
      fields: kind === 'case' ? {} : { difficulty: 'easy' }, editable: kind === 'case' ? {} : { difficulty: ['easy', 'hard'] }, chips: [], can_include: true, ships: true,
    };
  };
  const card = (id) => {
    const one = srv.rows.find((found) => found.id === id);
    return { key: `case:${id}`, lane: 'direct', why: 'You opened this item.', title: one.example.title, url: null, input: one.example.input, parts: [part('case', one), part('claim', one)] };
  };
  const put = (family, next) => {
    srv.rows = srv.rows.map((one) => (one.family === family ? next : one));
  };
  const routes = {
    'GET /api/state': state,
    'GET /api/policy': () => ({ rules: [], one_offs: [], tidy: [], contests: [], waiting: [], requests: [] }),
    'GET /api/versions': () => srv.versions,
    'GET /api/studio': () => studioOf({ stream: `t${srv.tag}`, to_land: srv.toLand, working: srv.working, job: srv.job, ...srv.studio }),
    'GET /api/studio/stream': stream,
    // An instruction is taken, and waits for the model.
    'POST /api/studio/say'(say) {
      srv.said = [...srv.said, saidOf(say.id, 'queued', { text: say.text, scope: say.scope, target: say.target })];
      srv.tag += 1;
      return stream();
    },
    // Keep in set and Leave out: plain judgements, and the example follows them.
    'POST /api/commit'(change) {
      for (const call of change.judgements) {
        srv.judged.set(call.item, { judgement: call, seq: srv.seq + 1, on_version: 1, reviewer: 'dana', at: '2026-01-01T00:00:00Z' });
        const id = call.item.slice(call.item.indexOf(':') + 1).split('/')[0];
        srv.rows = srv.rows.map((one) => (one.id === id ? { ...one, state: call.decision === 'in' ? 'kept' : 'out' } : one));
      }
      return receipt();
    },
    // Typed text is a new example of the same family, and it is kept.
    'POST /api/studio/edit'(edit) {
      const old = srv.rows.find((one) => one.id === edit.id);
      const by = `edit:${edit.by}`;
      srv.before.set(by, old);
      put(old.family, { ...old, id: `${old.id}-typed`, state: 'kept', example: { ...old.example, title: edit.title }, changed: { by, how: 'edited', say: '', before: old.example, undo: true, was_kept: false } });
      return { receipt: receipt(), stream: stream() };
    },
    // Undo brings the earlier example back as it was, with its id and its keep.
    'POST /api/studio/undo'(undo) {
      const old = srv.before.get(undo.id);
      put(old.family, old);
      return { receipt: receipt(), stream: stream() };
    },
    // What a model wrote for the first example goes into the set.
    'POST /api/studio/land'() {
      if (!srv.toLand) return { receipt: null, stream: stream() };
      srv.toLand = 0;
      const old = srv.rows[0];
      put(old.family, { ...old, id: `${old.id}-model`, state: 'check', example: { ...old.example, answer: 'A harder answer.' }, changed: rewritten('s1', old.example, { was_kept: old.state === 'kept' }) });
      return { receipt: receipt(), stream: stream() };
    },
  };
  // The model forgets a line it remembered. The answer is the stream, and the studio view lists what is left.
  // The server knows every instruction it took, so it forgets one a second time without a complaint.
  const forget = (id) => {
    const { prefs = [], brief = [] } = srv.studio;
    if (!prefs.some((one) => one.id === id) && !srv.forgotten.has(id)) return undefined;
    srv.forgotten.add(id);
    srv.studio = { ...srv.studio, prefs: prefs.filter((one) => one.id !== id), brief: brief.filter((line) => line.source !== `pref:${id}`) };
    srv.tag += 1;
    return stream();
  };
  srv.fetch = async (path, init) => {
    const at = decodeURIComponent(path.slice('/p/a'.length));
    const name = `${init.method} ${at}`;
    srv.asked.push(name);
    if (srv.down.has(name)) throw new TypeError('no answer');
    if (srv.held.has(name)) await new Promise((go) => srv.waiting.push(go));
    if (init.method === 'POST') srv.posts.push(at);
    const body = init.body === undefined ? undefined : JSON.parse(init.body);
    // One judgement the server does not take: the request was wrong, and nothing is recorded.
    if (srv.refuse && name === 'POST /api/commit') {
      srv.refuse = false;
      return { ok: false, status: 422, text: async () => JSON.stringify({ say: 'The server did not take it.' }) };
    }
    const forgot = init.method === 'POST' ? /^\/api\/studio\/prefs\/([^/]+)\/forget$/.exec(at) : null;
    if (forgot) {
      // The server forgets when it answers, not when it is asked. A read sent with the request sees the old set.
      for (let turn = 0; turn < 3; turn += 1) await null;
      if (srv.sorry) return { ok: false, status: 404, text: async () => JSON.stringify({ say: srv.sorry }) };
    }
    const data = forgot ? forget(forgot[1]) : at.startsWith('/api/card/case:') ? card(at.slice('/api/card/case:'.length)) : routes[name]?.(body);
    if (srv.unheard.has(name)) throw new TypeError('no answer');
    const status = data === undefined ? 404 : name === 'POST /api/studio/say' ? 202 : 200;
    return { ok: data !== undefined, status, text: async () => JSON.stringify(data ?? { say: `Nothing answers ${name}.` }) };
  };
  srv.release = () => {
    srv.held.clear();
    for (const go of srv.waiting.splice(0)) go();
  };
  return srv;
}

// The whole page on the real page files, with a server that answers at once. `where` is the address: the page of
// an eval set by default, "/" for a mined run, and the screen it opens on.
function studioPage(srv, { pathname = '/p/a/', hash = '' } = {}) {
  const dom = page();
  for (const id of ['top', 'banner', 'main', 'drawer', 'panel', 'toast']) {
    const el = dom.document.createElement('div');
    el.setAttribute('id', id);
    dom.body.append(el);
  }
  const context = vm.createContext({
    ...dom.globals,
    window: { addEventListener() {}, scrollTo() {} },
    location: { pathname, hash, replace() {} },
    history: { replaceState() {} },
    navigator: {},
    crypto: globalThis.crypto,
    URL,
    ResizeObserver: class {
      observe() {}
    },
    fetch: srv.fetch,
  });
  for (const name of ['studio-kit.js', 'stream.js', 'app.js']) vm.runInContext(source(name), context, { filename: name });
  const find = (fid) => dom.body.querySelectorAll('[data-fid]').find((one) => one.dataset.fid === fid) ?? null;
  return {
    dom,
    find,
    need(fid) {
      const found = find(fid);
      if (!found) throw new Error(`nothing on the page is named ${fid}`);
      return found;
    },
    // The server has answered, and the page has done all it does with the answer.
    async rest() {
      for (let turn = 0; turn < 40; turn += 1) await settle();
    },
    // The blocks on the page that offer to apply a judgement to similar examples.
    offered: () => classed(dom.body, 'after').map((block) => classed(block, 'after-title')[0].textContent),
    // What stands under the text of the open example, and the notes that say a judgement was not saved.
    under: () => classed(dom.body, 'stream-under').flatMap((under) => under.querySelectorAll('summary').map((one) => one.textContent)),
    unsaved: () => dom.body.querySelectorAll('[data-fid]').filter((one) => one.dataset.fid.startsWith('review:unsaved:')).map((one) => one.textContent),
    open: () => dom.body.querySelectorAll('button').filter((button) => button.dataset.fid?.startsWith('row:') && 'aria-current' in button.attrs).map((button) => button.dataset.fid),
  };
}

check('only a judgement of the expert opens "Apply this to similar examples": an edit, a landing and an undo never do', async () => {
  const BLOCK = ['✓Saved. Apply this to similar examples?'];
  const srv = studioServer([row('f1'), row('f2')]);
  const p = studioPage(srv);
  const states = () => srv.rows.map((one) => `${one.id} ${one.state}`);
  await p.rest();
  same([p.open(), p.offered()], [['row:f1'], []], 'the page opens on the first example, with no such block');
  same(p.under(), ['Material used (1 passage)'], 'the material the answer was written from opens under the text, and takes no room in the bar');

  p.need('review:call-in:claim:x-f1/a').click();
  await p.rest();
  same([states(), p.offered()], [['x-f1 kept', 'x-f2 check'], BLOCK], 'Keep in set saves the judgement and offers what the receipt suggests');

  p.need('edit:title').click();
  const editor = p.need('editor:title');
  editor.value = '';
  editor.type('A better title');
  editor.fire('keydown', { key: 'Enter' });
  await p.rest();
  same([states(), p.offered()], [['x-f1-typed kept', 'x-f2 check'], []], 'an edit lands with a receipt that carries a suggestion, and no block opens');

  p.need('changed:undo').click();
  await p.rest();
  same([states(), p.offered()], [['x-f1 kept', 'x-f2 check'], []], 'the undo brings the judged example back, and the block of its old judgement does not come back with it');

  p.need('row:f2').click();
  await p.rest();
  srv.toLand = 1;
  p.need('review:call-in:claim:x-f2/a').click();
  await p.rest();
  same(srv.posts, ['/api/commit', '/api/studio/edit', '/api/studio/undo', '/api/commit', '/api/studio/land'], 'what the page wrote: two judgements, an edit, an undo, and a landing beside the second judgement');
  same([states(), p.open(), p.offered()], [['x-f1-model check', 'x-f2 kept'], ['row:f2'], BLOCK], 'a landing on another example leaves the block of the judgement just made');

  p.need('row:f1').click();
  await p.rest();
  same(p.offered(), [], 'the example a model rewrote shows no block, though its landing came with a suggestion');

  // A judgement that was not saved says so until the expert dismisses it. A landing is no reason to drop it.
  const NOT_SAVED = ['Not saved. The server did not take it. What you typed is still here.Dismiss'];
  srv.refuse = true;
  p.need('review:call-in:claim:x-f1-model/a').click();
  await p.rest();
  same([states(), p.unsaved()], [['x-f1-model check', 'x-f2 kept'], NOT_SAVED], 'a judgement the server did not take says it was not saved');
  p.need('edit:title').click();
  p.need('editor:title').type(' again');
  p.need('editor:title').fire('keydown', { key: 'Enter' });
  await p.rest();
  same([states(), p.unsaved()], [['x-f1-model-typed kept', 'x-f2 kept'], []], 'the edited text is another example, so the note is not on it');
  p.need('changed:undo').click();
  await p.rest();
  same([states(), p.unsaved()], [['x-f1-model check', 'x-f2 kept'], NOT_SAVED], 'the undo brings the example back, and it still says its judgement was not saved');
});

check('on the real page an instruction that was taken is followed to its end, though the read after it gets no answer', async () => {
  const srv = studioServer([row('f1'), row('f2')]);
  const p = studioPage(srv);
  await p.rest();
  const views = () => srv.asked.filter((name) => name === 'GET /api/studio').length;
  const alerts = () => classed(p.dom.body, 'stream-alert')[0].children.map((one) => one.children[0].textContent);
  same(p.dom.timers.size, 0, 'reads planned while nothing works');
  const before = views();
  const box = p.need('say');
  box.type('Make this harder');
  // The app stops answering reads of the studio view right after it took the instruction.
  srv.down.add('GET /api/studio');
  box.fire('keydown', { key: 'Enter' });
  await p.rest();
  same([srv.posts.at(-1), views() - before], ['/api/studio/say', 1], 'the instruction was taken, and the page asked for the view once');
  same([p.dom.timers.size, alerts()], [1, ['The app does not answer. The page keeps trying. What you typed is still here.']], 'the page plans to ask again, and says that the app does not answer');
  await p.dom.tick();
  await p.rest();
  same([views() - before, p.dom.timers.size, alerts().length], [2, 1, 1], 'it asks again after the pause, one request, and goes on while there is no answer');
  srv.down.clear();
  srv.working = 1;
  await p.dom.tick();
  await p.rest();
  same([p.dom.timers.size, alerts()], [1, []], 'the app is back and the model works: the page goes on asking, and the sentence is gone');
  srv.working = 0;
  await p.dom.tick();
  await p.rest();
  same(p.dom.timers.size, 0, 'a fresh view that says no work is left ends the asking');
});

check('on the real page a job that runs is followed through reads with no answer by one timer, not two', async () => {
  const srv = studioServer([row('f1'), row('f2')]);
  srv.job = { id: 'j1', kind: 'generate', state: 'running', say: 'Writing examples', steps: [], started: '2026-01-01T00:00:00Z', finished: null, written: 0, left_out: 0, failed_asks: 0, error: '' };
  const p = studioPage(srv);
  await p.rest();
  const views = () => srv.asked.filter((name) => name === 'GET /api/studio').length;
  same(p.dom.timers.size, 1, 'while the job runs the page plans its next read');
  srv.down.add('GET /api/studio');
  for (const turn of [1, 2]) {
    const before = views();
    await p.dom.tick();
    await p.rest();
    same([views() - before, p.dom.timers.size], [1, 1], `read ${turn} with no answer: one request, and one timer plans the next`);
  }
  srv.down.clear();
  await p.dom.tick();
  await p.rest();
  same([p.dom.timers.size, classed(p.dom.body, 'stream-alert')[0].children.length], [1, 0], 'the app is back: the job is followed again, and the sentence is gone');
  srv.job = { ...srv.job, state: 'ready', finished: '2026-01-01T00:01:00Z' };
  await p.dom.tick();
  await p.rest();
  // The timer that is left takes the toast about the job away.
  const before = views();
  await p.dom.tick();
  await p.rest();
  same([views() - before, p.dom.timers.size], [0, 0], 'the job ended, and nothing more is asked');
});

// ---- the Policy screen, and a card of a mined run, on the real page

const VERSIONS = [
  { version: 0, seq: 0, at: null, reviewer: '', summary: 'Mined set', cases_in: 2, claims_in: 2, trust: 0 },
  { version: 1, seq: 2, at: '2026-01-01T00:00:00Z', reviewer: 'dana', summary: '2 judgements, Rebased on the new run', cases_in: 2, claims_in: 2, trust: 0.5 },
  { version: 2, seq: 3, at: '2026-01-02T00:00:00Z', reviewer: 'dana', summary: 'Rebased on the new run', cases_in: 2, claims_in: 2, trust: 0.6 },
];
const versionLines = (p) => classed(p.dom.body, 'score-row').map((line) => line.children[0].textContent);
const emptyRules = (p) => classed(p.dom.body, 'policy-main')[0].querySelectorAll('p.muted').map((one) => one.textContent)[0];

check('the Policy screen of an eval set names no author for a new version, and says how a lesson comes to be now', async () => {
  const srv = studioServer([row('f1'), row('f2')]);
  srv.versions = VERSIONS;
  const p = studioPage(srv, { hash: '#policy' });
  await p.rest();
  same(versionLines(p), ['v2 The examples changed', 'v1 2 judgements, the examples changed', 'v0 The first set'],
    'the version history: an edit of the expert, an undo and a rewrite by the model all read as a change of the examples');
  same(emptyRules(p), 'No lessons yet. A lesson appears when you apply a judgement to similar examples.', 'the empty list of lessons says what is true with the stream');
});

// ---- Policy: what the model remembers from the instructions

// The oldest line is first. When what the model is told is full, the oldest lines are the ones left out.
const PREFS = [
  { id: 'p1', say: 'Keep answers short.', text: 'Make this one shorter. From now on keep every answer short.', told: false },
  { id: 'p2', say: 'Name the season in every question.', text: 'always name the season', told: true },
];
const THIRD = { id: 'p3', say: 'Use plain words.', text: 'plain words please', told: true };
// The server lists the newest lines up to its limit. A line more pushes the oldest one off the list, and the
// oldest one is listed again when a newer line goes.
const SIX = [1, 2, 3, 4, 5, 6].map((n) => ({ id: `s${n}`, say: `Wish ${n}.`, text: `wish ${n}`, told: true }));
const SEVENTH = { id: 's7', say: 'Wish 7.', text: 'wish 7', told: true };
const BRIEF = [
  { say: 'Task: Rules of the game', source: 'plan', note: null },
  { say: 'Preference: Name the season in every question.', source: 'pref:p2', note: null },
];
const NOT_TOLD = 'The model is not told this now, because what it is told is full. Retire a lesson you no longer need to make room.';
const ASK = 'Remove this line? There is no undo.';
const NO_ANSWER = 'The app did not answer. Check that it is still running, then try again.';
const OLDER = 'This studio is older than the page. It cannot show the full list here. Restart the studio and reload this page.';
const RUNNING = { id: 'j1', kind: 'generate', state: 'running', say: 'Writing examples', steps: [], started: '2026-01-01T00:00:00Z', finished: null, written: 0, left_out: 0, failed_asks: 0, error: '' };
const policyBlock = (p, title) => classed(p.dom.body, 'block').find((one) => one.querySelectorAll('h2')[0].textContent.startsWith(title)) ?? null;
// The block as the expert reads it: its title, the sentences outside the list, and the sentences of each line.
function remembered(p) {
  const block = policyBlock(p, 'The model remembers');
  const items = block.querySelectorAll('li');
  const inItems = new Set(items.flatMap((item) => item.querySelectorAll('p')));
  return {
    title: block.querySelectorAll('h2')[0].textContent,
    says: block.querySelectorAll('p').filter((one) => !inItems.has(one)).map((one) => one.textContent),
    items: items.map((item) => item.querySelectorAll('p').map((one) => one.textContent)),
    buttons: block.querySelectorAll('button').map((one) => [one.dataset.fid, one.textContent, !one.disabled]),
  };
}
// What the model is told, line by line: the sentence and where it is from.
const told = (p) => classed(p.dom.body, 'brief').flatMap((list) => list.querySelectorAll('li')).map((line) => [line.querySelectorAll('p')[0].textContent, classed(line, 'brief-from')[0].textContent]);
const forgets = (srv) => srv.posts.filter((at) => at.includes('/prefs/'));
const focused = (p) => p.dom.document.activeElement.dataset?.fid ?? null;
// The toast as the expert sees it: its words while it shows, and none once it is taken away.
const toasted = (p) => {
  const toast = p.dom.document.getElementById('toast');
  return toast.hidden ? '' : toast.textContent;
};
const views = (srv) => srv.asked.filter((name) => name === 'GET /api/studio').length;
const policyOf = async (studio, job = null) => {
  const srv = studioServer([row('f1'), row('f2')]);
  srv.studio = studio;
  srv.job = job;
  const p = studioPage(srv, { hash: '#policy' });
  await p.rest();
  return { srv, p };
};

check('the Policy screen lists what the model remembers: each line, the words it came from, and whether the model is told it', async () => {
  const { p } = await policyOf({ prefs: PREFS, brief: BRIEF });
  same(remembered(p), {
    title: 'The model remembers (2)',
    says: ['The newest lasting wishes the model took from your instructions. The model is told each line each time it starts to write or rewrite examples, unless the line says it is not told.'],
    items: [
      ['Keep answers short.', 'From your instruction Make this one shorter. From now on keep every answer short.', NOT_TOLD],
      ['Name the season in every question.', 'From your instruction always name the season'],
    ],
    buttons: [['remember:p1', 'Remove', true], ['remember:p2', 'Remove', true]],
  }, 'the block, with a warning on the line the brief had no room for');
  same(told(p), [['Task: Rules of the game', 'From the plan'], ['Preference: Name the season in every question.', 'Remembered from your instruction']],
    'and the line the model is told says in "What the model is told" where it is from');
  const titles = classed(p.dom.body, 'policy-main')[0].querySelectorAll('h2').map((one) => one.textContent);
  same(titles.slice(0, 3), ['Lessons (0 of 12)', 'Waiting lessons (0)', 'The model remembers (2)'], 'it stands right under the lessons');
});

check('with nothing remembered, the Policy screen says how a line comes to be there, and a mined run has no such block', async () => {
  const { p } = await policyOf({ prefs: [] });
  same(remembered(p), {
    title: 'The model remembers (0)',
    says: ['Nothing yet. When an instruction about one example or the whole set states a lasting wish, the model may keep it. The newest ones are listed here. The model is told a listed wish each time it starts to write or rewrite examples, as long as there is room for it. A request for new examples adds none.'],
    items: [],
    buttons: [],
  }, 'the empty block');
  same(policyBlock(p, 'The model remembers').querySelectorAll('ul').length, 0, 'with no list in it for a reader to walk into');
  const long = await policyOf({ prefs: [
    { id: 'p3', say: 'Be plain.', text: `${'w'.repeat(300)} end`, told: true },
    { id: 'p4', say: 'Be kind.', text: '  ', told: true },
    { id: 'p5', say: 'Be brief.', text: `${'w'.repeat(239)}😀${'x'.repeat(40)}`, told: true },
    { id: 'p6', say: 'Be exact.', text: `  ${'w'.repeat(240)}  `, told: true },
    { id: 'p7', say: 'Be warm.', text: `${'w'.repeat(239)}😀`, told: true },
  ] });
  same(remembered(long.p).items, [
    ['Be plain.', `From your instruction ${'w'.repeat(240)}…`],
    ['Be kind.'],
    ['Be brief.', `From your instruction ${'w'.repeat(239)}😀…`],
    ['Be exact.', `From your instruction ${'w'.repeat(240)}`],
    ['Be warm.', `From your instruction ${'w'.repeat(239)}😀`],
  ], 'long words are cut short between two characters, a line with no words names none, and words that fit are not cut, with a character of two code units counted once');
  const mined = studioPage(minedServer(), { pathname: '/', hash: '#policy' });
  await mined.rest();
  same(policyBlock(mined, 'The model remembers'), null, 'a mined run has no model that remembers');
});

check('before the set is read, the Policy screen does not say that the model remembers nothing', async () => {
  const srv = studioServer([row('f1')]);
  srv.studio = { prefs: PREFS, brief: BRIEF };
  srv.down.add('GET /api/studio');
  const p = studioPage(srv, { hash: '#policy' });
  await p.rest();
  same(remembered(p), { title: 'The model remembers', says: ['Loading what the model remembers…'], items: [], buttons: [] }, 'the first read had no answer, and the page names no count and no empty list');
  srv.down.clear();
  await p.dom.tick();
  await p.rest();
  same([remembered(p).title, remembered(p).items.length], ['The model remembers (2)', 2], 'and the list once the app answers');
});

check('a studio older than the page sends no list, and the Policy screen says so in place of a count or "Nothing yet"', async () => {
  const { p } = await policyOf({});
  same(remembered(p), {
    title: 'The model remembers',
    says: [OLDER],
    items: [],
    buttons: [],
  }, 'the block of a view with no list');

  // An older studio took the place of this one while a question was open, and it refuses the removal.
  const back = await policyOf({ prefs: PREFS, brief: BRIEF });
  back.p.need('remember:p1').click();
  back.srv.studio = {};
  back.srv.sorry = 'There is no such instruction.';
  back.p.need('remember:yes:p1').click();
  await back.p.rest();
  same(remembered(back.p), { title: 'The model remembers', says: [OLDER, 'There is no such instruction.'], items: [], buttons: [] },
    'the view that comes after the refusal has no list, and the sentence of the server stands under the notice');
});

check('Remove on the Policy screen asks first, then the server forgets the line and the page reads the set again', async () => {
  const { srv, p } = await policyOf({ prefs: PREFS, brief: BRIEF });

  p.need('remember:p1').click();
  await p.rest();
  same([forgets(srv), remembered(p).items[0], remembered(p).buttons, focused(p)], [
    [],
    ['Keep answers short.', 'From your instruction Make this one shorter. From now on keep every answer short.', NOT_TOLD, ASK],
    [['remember:yes:p1', 'Remove the line', true], ['remember:no:p1', 'Cancel', true], ['remember:p2', 'Remove', true]],
    'remember:yes:p1',
  ], 'the first press asks, sends nothing, and puts the focus on the answer');

  p.need('remember:no:p1').click();
  await p.rest();
  same([forgets(srv), remembered(p).buttons, focused(p)], [[], [['remember:p1', 'Remove', true], ['remember:p2', 'Remove', true]], 'remember:p1'], 'Cancel leaves the line, and the focus is back on its button');

  p.need('remember:p1').click();
  const before = srv.asked.length;
  srv.held.add('POST /api/studio/prefs/p1/forget');
  p.need('remember:yes:p1').click();
  await p.rest();
  same([remembered(p).buttons, toasted(p)], [[['remember:yes:p1', 'Removing…', false], ['remember:no:p1', 'Cancel', false], ['remember:p2', 'Remove', false]], ''],
    'while the server works, every button of the block is off, and the page does not say yet that the line is removed');
  p.need('remember:yes:p1').click();
  srv.release();
  await p.rest();
  same(srv.asked.slice(before), ['POST /api/studio/prefs/p1/forget', 'GET /api/studio', 'GET /api/studio/stream'],
    'one request forgets it however often the button is pressed, then the set is read again, and so is the stream that lists the same lines');
  same([remembered(p).title, remembered(p).items, told(p).map(([say]) => say)], ['The model remembers (1)', [['Name the season in every question.', 'From your instruction always name the season']], ['Task: Rules of the game', 'Preference: Name the season in every question.']],
    'the line is gone from the block, and what the model is told still holds the line that is left');
  same([toasted(p), focused(p)], ['Removed the line.', 'remember:p2'], 'once the server has answered the page says so, and the focus goes to the next line');

  p.need('remember:p2').click();
  p.need('remember:yes:p2').click();
  await p.rest();
  same([remembered(p).title, told(p), focused(p)], ['The model remembers (0)', [['Task: Rules of the game', 'From the plan']], 'tab:policy'],
    'the last line is gone from the block and from what the model is told, and the focus goes to the tab');
});

check('after a line is removed the focus goes to the line that took its place', async () => {
  const { p } = await policyOf({ prefs: [...PREFS, THIRD], brief: BRIEF });
  p.need('remember:p2').click();
  p.need('remember:yes:p2').click();
  await p.rest();
  same([remembered(p).buttons.map(([fid]) => fid), focused(p)], [['remember:p1', 'remember:p3'], 'remember:p3'], 'the middle line of three goes, and the line after it has the focus');
  p.need('remember:p3').click();
  p.need('remember:yes:p3').click();
  await p.rest();
  same([remembered(p).buttons.map(([fid]) => fid), focused(p)], [['remember:p1'], 'remember:p1'], 'the last line goes, and the line before it has the focus');

  const away = await policyOf({ prefs: PREFS, brief: BRIEF }, RUNNING);
  const planned = away.p.dom.timers.size;
  away.p.need('remember:p1').click();
  away.p.need('remember:yes:p1').click();
  away.p.need('tab:policy').focus();
  await away.p.rest();
  same([remembered(away.p).buttons.map(([fid]) => fid), focused(away.p)], [['remember:p2'], 'tab:policy'], 'a reader who went elsewhere while the server worked is left there');
  // One more timer than before: the one that takes the toast away.
  same([planned, away.p.dom.timers.size], [1, 2], 'and while a job runs, the read after the removal takes the place of the planned read');
});

check('a line is removed although the read after it has no answer: the page says it is removed and reads again later', async () => {
  const { srv, p } = await policyOf({ prefs: PREFS, brief: BRIEF });
  srv.down.add('GET /api/studio');
  p.need('remember:p1').click();
  p.need('remember:yes:p1').click();
  await p.rest();
  same([forgets(srv), toasted(p), remembered(p).says.length, remembered(p).buttons], [['/api/studio/prefs/p1/forget'], 'Removed the line.', 1, [['remember:p1', 'Remove', true], ['remember:p2', 'Remove', true]]],
    'the server forgot it, so the page reports no failure and closes the question, with the old list until a read answers');
  srv.down.clear();
  await p.dom.tick();
  await p.rest();
  same([remembered(p).title, remembered(p).buttons], ['The model remembers (1)', [['remember:p2', 'Remove', true]]], 'the next read shows the list without the line');
});

check('a read that comes while the question is open leaves it open, and a line that goes away takes its question with it', async () => {
  const { srv, p } = await policyOf({ prefs: SIX }, RUNNING);
  const later = SIX.slice(1).map((one) => `remember:${one.id}`);
  p.need('remember:s1').click();
  await p.dom.tick();
  await p.rest();
  same([remembered(p).buttons.map(([fid]) => fid), focused(p)], [['remember:yes:s1', 'remember:no:s1', ...later], 'remember:yes:s1'], 'the page read the set again, and the question and the focus are where they were');

  // A newer line arrives, so the oldest one is off the list, which is as long as before. Then another window
  // removes the newer line, and the oldest one is listed again.
  srv.studio = { prefs: [...SIX.slice(1), SEVENTH] };
  await p.dom.tick();
  await p.rest();
  same(remembered(p).buttons.map(([fid]) => fid), [...later, 'remember:s7'], 'the line is off the list, and so is its question');
  srv.studio = { prefs: SIX };
  await p.dom.tick();
  await p.rest();
  same(remembered(p).buttons, SIX.map((one) => [`remember:${one.id}`, 'Remove', true]), 'when the line is listed again, the old question does not come back with it');
});

check('a question whose line went away while another screen was open does not come back with the line', async () => {
  const { srv, p } = await policyOf({ prefs: SIX }, RUNNING);
  p.need('remember:s1').click();
  p.need('tab:stream').click();
  await p.rest();
  // A newer line pushes the oldest one off the list, and then another window removes the newer line. Both
  // views come while Examples is open, and both list as many lines as before.
  srv.studio = { prefs: [...SIX.slice(1), SEVENTH] };
  await p.dom.tick();
  await p.rest();
  srv.studio = { prefs: SIX };
  await p.dom.tick();
  await p.rest();
  p.need('tab:policy').click();
  await p.rest();
  same(remembered(p).buttons, SIX.map((one) => [`remember:${one.id}`, 'Remove', true]), 'back on Policy the line is listed again, with no question open on it');
});

check('a removal that fails is followed by reads until the app answers, so a line the server forgot all the same goes from the list', async () => {
  const { srv, p } = await policyOf({ prefs: PREFS, brief: BRIEF });
  // The server forgets the line, its answer is lost on the way, and the read after it has no answer.
  srv.unheard.add('POST /api/studio/prefs/p1/forget');
  srv.down.add('GET /api/studio');
  p.need('remember:p1').click();
  p.need('remember:yes:p1').click();
  await p.rest();
  same([remembered(p).says.slice(1), remembered(p).buttons.map(([fid]) => fid), toasted(p), p.dom.timers.size],
    [[NO_ANSWER], ['remember:yes:p1', 'remember:no:p1', 'remember:p2'], '', 1],
    'the page cannot know that the line is forgotten: it says the app did not answer, keeps the question, and plans to read again');
  const reads = views(srv);
  await p.dom.tick();
  await p.rest();
  same([views(srv) - reads, remembered(p).buttons.map(([fid]) => fid), p.dom.timers.size], [1, ['remember:yes:p1', 'remember:no:p1', 'remember:p2'], 1],
    'the read it planned has no answer either: one request, the old list, and another read is planned');
  srv.down.clear();
  await p.dom.tick();
  await p.rest();
  same([remembered(p).title, remembered(p).buttons, p.dom.timers.size], ['The model remembers (1)', [['remember:p2', 'Remove', true]], 0],
    'the read that answers shows the list without the line and without its question, and nothing more is asked');

  const refused = await policyOf({ prefs: PREFS, brief: BRIEF });
  // The set was replaced, so the server does not know the instruction, and the read after the refusal has no answer.
  refused.srv.studio = { prefs: [PREFS[1]], brief: BRIEF };
  refused.srv.sorry = 'There is no such instruction.';
  refused.srv.down.add('GET /api/studio');
  refused.p.need('remember:p1').click();
  refused.p.need('remember:yes:p1').click();
  await refused.p.rest();
  same([remembered(refused.p).says.slice(1), remembered(refused.p).buttons.map(([fid]) => fid), refused.p.dom.timers.size],
    [['There is no such instruction.'], ['remember:yes:p1', 'remember:no:p1', 'remember:p2'], 1],
    'after a refusal the page shows the old list for now, and plans to read again');
  await refused.p.dom.tick();
  await refused.p.rest();
  same([remembered(refused.p).buttons.map(([fid]) => fid), refused.p.dom.timers.size], [['remember:yes:p1', 'remember:no:p1', 'remember:p2'], 1],
    'the read it planned has no answer either, and another read is planned');
  refused.srv.down.clear();
  await refused.p.dom.tick();
  await refused.p.rest();
  same(remembered(refused.p).buttons, [['remember:p2', 'Remove', true]], 'the read that answers shows the list the server has now');
});

check('a line that is gone when Remove is pressed: the page shows the list as it is now, and says what the server said when it refuses', async () => {
  const { srv, p } = await policyOf({ prefs: PREFS, brief: BRIEF });
  // Another window removed the first line. The server forgets a line a second time without a complaint.
  srv.studio = { prefs: [PREFS[1]], brief: BRIEF };
  srv.forgotten.add('p1');
  p.need('remember:p1').click();
  p.need('remember:yes:p1').click();
  await p.rest();
  same([remembered(p).title, remembered(p).says.length, remembered(p).buttons, toasted(p), focused(p)], ['The model remembers (1)', 1, [['remember:p2', 'Remove', true]], 'Removed the line.', 'remember:p2'],
    'removed in another window first: the line is gone, with no complaint, and the focus is on the line that is left');

  const other = await policyOf({ prefs: PREFS, brief: BRIEF });
  // The set was replaced, and the server does not know the instruction.
  other.srv.studio = { prefs: [PREFS[1]], brief: BRIEF };
  other.srv.sorry = 'There is no such instruction.';
  other.p.need('remember:p1').click();
  other.p.need('remember:yes:p1').click();
  await other.p.rest();
  const shown = remembered(other.p);
  same([shown.title, shown.says.slice(1), shown.buttons, toasted(other.p), focused(other.p)], ['The model remembers (1)', ['There is no such instruction.'], [['remember:p2', 'Remove', true]], '', 'remember:p2'],
    'the sentence of the server, under the list the server has now, no word of a removal, and the focus on the line that is left');
  same(policyBlock(other.p, 'The model remembers').querySelectorAll('p.error').map((one) => one.attrs.role), ['alert'], 'and the sentence is read out');

  const down = await policyOf({ prefs: PREFS, brief: BRIEF });
  down.srv.down.add('POST /api/studio/prefs/p2/forget');
  down.p.need('remember:p2').click();
  down.p.need('remember:yes:p2').click();
  await down.p.rest();
  same([remembered(down.p).says.slice(1), remembered(down.p).buttons.map(([fid]) => fid), toasted(down.p), focused(down.p)],
    [[NO_ANSWER], ['remember:p1', 'remember:yes:p2', 'remember:no:p2'], '', 'remember:yes:p2'],
    'when the app does not answer, the question stays open with the focus on its answer, so the answer can be given again');
  down.srv.down.clear();
  down.p.need('remember:yes:p2').click();
  await down.p.rest();
  same([remembered(down.p).title, remembered(down.p).says.length, forgets(down.srv)], ['The model remembers (1)', 1, ['/api/studio/prefs/p2/forget']],
    'and given again once the app answers, it removes the line and takes the sentence away');
});

check('a removal that starts takes away "Removed the line." from the one before, so it never stands beside a refusal', async () => {
  const { srv, p } = await policyOf({ prefs: [...PREFS, THIRD], brief: BRIEF });
  p.need('remember:p1').click();
  p.need('remember:yes:p1').click();
  await p.rest();
  same(toasted(p), 'Removed the line.', 'the first removal worked, and the page says so');

  // The expert removes another line while that sentence still shows. The server takes its time, then refuses.
  srv.sorry = 'There is no such instruction.';
  srv.held.add('POST /api/studio/prefs/p2/forget');
  p.need('remember:p2').click();
  p.need('remember:yes:p2').click();
  await p.rest();
  same([remembered(p).buttons[0], toasted(p)], [['remember:yes:p2', 'Removing…', false], ''], 'while the second removal is on its way, the sentence about the first one is gone');
  srv.release();
  await p.rest();
  same([remembered(p).says.slice(1), toasted(p)], [['There is no such instruction.'], ''], 'the server refused, and the page says that and nothing of a removal');
});

const MINED = JSON.parse(readFileSync(join(dirname(fileURLToPath(import.meta.url)), 'mined_run.json'), 'utf8'));

// A mined run as its mock serves it (tests/workbench/mock_api.py), with the first card of its Review screen.
function minedServer() {
  const srv = { asked: [] };
  srv.fetch = async (path, init) => {
    const name = `${init.method} ${path.split('?')[0]}`;
    srv.asked.push(name);
    const data = name === 'GET /api/versions' ? VERSIONS : MINED[name];
    return { ok: data !== undefined, status: data === undefined ? 404 : 200, text: async () => JSON.stringify(data ?? { say: `Nothing answers ${name}.` }) };
  };
  return srv;
}

check('a card of a mined run has the box for the reason of a judgement, and its Policy screen keeps the words of the engine', async () => {
  const review = studioPage(minedServer(), { pathname: '/' });
  await review.rest();
  const [card] = MINED['GET /api/batch'].cards;
  same(classed(review.dom.body, 'card').length, 1, 'the card on the Review screen');
  const boxes = review.dom.body.querySelectorAll('textarea.why');
  same(boxes.map((box) => box.dataset.fid).sort(), card.parts.map((part) => `review:why:${part.key}`).sort(), 'every part of the card has the box that asks why');
  same([...new Set(boxes.map((box) => box.attrs.placeholder))], ['Why? Your own words help suggest what else to change.'], 'and the box says what the words are for');

  const policy = studioPage(minedServer(), { pathname: '/', hash: '#policy' });
  await policy.rest();
  same(versionLines(policy), ['v2 Rebased on the new run', 'v1 2 judgements, Rebased on the new run', 'v0 Mined set'], 'the version history of a mined run, as the engine words it');
});

// ---- new examples: one button over the list, and the box asks for them with a count

// What the box shows about its scope: the chips that are pressed, its title, its sentence, whether the count is
// on the page, and the button that sends.
const boxNow = (p) => ({
  pressed: ['one', 'all', 'new'].filter((name) => p.find(`scope:${name}`).attrs['aria-pressed'] === 'true'),
  title: classed(p.main, 'stream-box-title')[0].textContent,
  say: classed(p.main, 'stream-scope-say')[0].textContent,
  count: classed(p.main, 'stream-howmany')[0].hidden ? null : p.need('new:count').value,
  send: [p.need('say:send').textContent, !p.need('say:send').disabled],
});
// The count field as the expert sets it: the old number is typed over.
const setCount = (p, value) => {
  const field = p.need('new:count');
  field.value = '';
  field.setSelectionRange(0, 0);
  field.type(value);
};

check('how many new examples a field asks for is a whole number the server takes, and the sentence by the box says what they add', async () => {
  const { countOf, scopeWords, saidWords, saidNotes } = streamPage().words;
  same(['5', 5, ' 12 ', '40', '1'].map(countOf), [5, 5, 12, 40, 1], 'numbers the server takes');
  same(['0', '41', '2.5', '', 'x', '-3', '1e1', undefined, null].map(countOf), [null, null, null, null, null, null, null, null, null], 'what it does not take');
  const rows = [row('f1'), row('f2', 'kept'), row('f3', 'out')];
  same(scopeWords('new', rows, rows[0], 5), 'Adds 5 new examples. The 2 examples in the set stay as they are.', 'new examples beside a set');
  same(scopeWords('new', [row('f1')], null, 1), 'Adds 1 new example. The 1 example in the set stays as it is.', 'one beside a set of one');
  same(scopeWords('new', [row('f3', 'out')], null, 3), 'Adds 3 new examples.', 'into a set with every example left out');
  same(scopeWords('new', rows, rows[0], null), 'Choose how many to add, from 1 to 40.', 'a count the server would not take');
  same([saidWords({ state: 'answered', scope: 'new' }), saidWords({ state: 'answered', scope: 'all' })], ['Nothing was added.', 'Answered. Nothing changed.'], 'a request that added nothing');
  same(saidNotes({ state: 'landed', scope: 'new', left_out: 1, failed: 1 }), ['1 of the new examples is under Left out.', '1 answer of the model could not be used, so a new example may be missing or may not have been checked.'],
    'what a request for new examples adds under its line: where the ones left out are, and that an answer of the model was lost');
  same(saidNotes({ state: 'landed', scope: 'new', failed: 2 }), ['2 answers of the model could not be used, so a new example may be missing or may not have been checked.'], 'the same for two answers');
  same(saidNotes({ state: 'landed', scope: 'all', left_out: 2, failed: 1 }).length, 2, 'an instruction for the whole set still says which answers could not be used');
});

check('Generate new examples turns the box into a request with a count, and the request goes out as one instruction that names no example', async () => {
  const p = streamPage();
  await p.start([row('f1'), row('f2', 'kept'), row('f3', 'out')]);
  const says = () => p.to('/api/studio/say').map((call) => call.body);
  const button = p.need('new:open');
  same([button.textContent, button.attrs['aria-pressed'], boxNow(p)], ['+ Generate new examples', 'false', { pressed: ['one'], title: 'Tell the model what to change in', say: 'Changes only: f1', count: null, send: ['Send', false] }],
    'at rest the list has its button, and the box changes the open example');

  button.click();
  same(boxNow(p), { pressed: ['new'], title: 'Ask the model for', say: 'Adds 5 new examples. The 2 examples in the set stay as they are.', count: '5', send: ['Generate 5 examples', true] },
    'the button turns the box into a request for five, ready to send with no words');
  same([p.active() === p.box, p.need('new:open').attrs['aria-pressed'], p.box.placeholder.startsWith('What should the new examples cover?'), classed(p.main, 'stream-keys').at(-1).textContent],
    [true, 'true', true, 'Enter generates. Shift with Enter starts a new line.'], 'the focus is in the box, which asks what they should cover');
  same([0, 1, 2].map((at) => p.need(`suggest:new:${at}`).textContent), ['Harder than the ones in the set', 'Cases the set does not cover yet', 'More like the ones I kept'], 'its suggestions');

  for (const bad of ['0', '41', '', '2.5']) {
    setCount(p, bad);
    p.box.fire('keydown', { key: 'Enter' });
    same([boxNow(p).say, boxNow(p).send], ['Choose how many to add, from 1 to 40.', ['Generate', false]], `a count of ${JSON.stringify(bad)} is not sent, and the box says what it takes`);
  }
  same(says(), [], 'nothing went out');
  setCount(p, '1');
  same([boxNow(p).say, boxNow(p).send], ['Adds 1 new example. The 2 examples in the set stay as they are.', ['Generate 1 example', true]], 'a request for one');
  setCount(p, '3');
  p.box.type('harder ones');
  same(p.box.fire('keydown', { key: 'Enter' }).defaultPrevented, true, 'Enter in the box sends it');
  await settle();
  same(says(), [{ id: 'id-1', text: 'harder ones', scope: 'new', target: null, count: 3 }], 'the request: the words, the count, and no example');
  same([boxNow(p), p.box.value, p.active() === p.box], [{ pressed: ['one'], title: 'Tell the model what to change in', say: 'Changes only: f1', count: null, send: ['Send', false] }, '', true],
    'after it is sent the box is empty and changes the open example again');
  same(stripLines(p), ['harder ones | as 3 new examples | Sending…'], 'its line over the box');

  p.answer(p.to('/api/studio/say')[0], 202, streamOf('t1', [row('f1'), row('f2', 'kept'), row('f3', 'out')], { said: [saidOf('id-1', 'running', { text: 'harder ones', scope: 'new', target: null, family: null, count: 3 })] }));
  await settle();
  same(stripLines(p), ['harder ones | as 3 new examples | Working. | Stop'], 'the line while the model writes');

  p.need('scope:new').click();
  same([boxNow(p).pressed, boxNow(p).count], [['new'], '3'], 'the New examples chip asks for them too, with the count from before');
  same([p.need('new:count').fire('keydown', { key: 'Enter', shiftKey: true }).defaultPrevented, says().length], [false, 1], 'Shift with Enter in the count sends nothing, as in the box');
  p.need('new:count').fire('keydown', { key: 'Enter' });
  await settle();
  same(says()[1], { id: 'id-2', text: '', scope: 'new', target: null, count: 3 }, 'Enter in the count sends a request with no words');
});

check('the request for new examples ends when the expert opens an example, presses Esc or picks another scope, and what was typed stays', async () => {
  const p = streamPage();
  await p.start([row('f1'), row('f2', 'kept')]);
  const pressed = () => boxNow(p).pressed;
  p.need('new:open').click();
  p.find('row:f1').click();
  await settle();
  same([pressed(), p.find('row:f1').attrs['aria-current']], [['one'], 'true'], 'a click on the open example ends the request too');
  p.need('scope:all').click();
  p.need('new:open').click();
  p.box.type('about zone defense');
  p.find('row:f2').click();
  await settle();
  same([pressed(), p.box.value], [['all'], 'about zone defense'], 'opening an example gives the scope from before back, so the words do not go out as a request for new examples');
  p.need('new:open').click();
  same([p.press(p.box, 'Escape').defaultPrevented, pressed(), p.box.value], [true, ['all'], 'about zone defense'], 'Esc in the box does the same');
  same(p.press(p.box, 'Escape').defaultPrevented, false, 'and is left alone when the box asks for nothing new');
  p.need('new:open').click();
  same([p.press(p.need('new:count'), 'Escape').defaultPrevented, pressed()], [true, ['all']], 'Esc in the count too');
  p.need('new:open').click();
  p.need('scope:one').click();
  same(pressed(), ['one'], 'another scope takes its place');
  p.need('new:open').click();
  p.need('new:open').click();
  p.find('row:f1').click();
  await settle();
  same(pressed(), ['one'], 'pressed twice, it still returns to the scope before it');
});

check('a reload keeps the count and an unsent request for new examples, and never opens on a request', async () => {
  const store = new Map();
  const kept = () => JSON.parse(store.get('evalstudio:stream:/p/a'));
  const first = streamPage({ store });
  await first.start([row('f1')]);
  first.need('scope:all').click();
  first.need('new:open').click();
  setCount(first, '7');
  same([kept().scope, kept().count], ['all', '7'], 'the store holds the scope from before the request, and the count');
  first.box.type('late-game ones');
  first.box.fire('keydown', { key: 'Enter' });
  await settle();
  same(kept().outbox, [{ id: 'id-1', text: 'late-game ones', scope: 'new', target: null, count: 7 }], 'a request that got no answer is stored as it was sent');

  const p = streamPage({ store, ids: 10 });
  await p.start([row('f1')]);
  same([boxNow(p).pressed, boxNow(p).count], [['all'], null], 'the page opens on the scope from before');
  same(p.to('/api/studio/say').map((call) => call.body), [{ id: 'id-1', text: 'late-game ones', scope: 'new', target: null, count: 7 }], 'and sends the stored request again under its id');
  p.need('new:open').click();
  same(boxNow(p).count, '7', 'the count is the one the expert chose');

  const bad = new Map([['evalstudio:stream:/p/a', JSON.stringify({ count: '99', outbox: [{ id: 'a', text: '', scope: 'new', target: null, count: 0 }, { id: 'b', text: '', scope: 'all', target: null }, { id: 'c', text: '', scope: 'new', target: null, count: 2 }] })]]);
  const q = streamPage({ store: bad });
  await q.start([row('f1')]);
  same(q.to('/api/studio/say').map((call) => call.body), [{ id: 'c', text: '', scope: 'new', target: null, count: 2 }], 'a stored request with a count the server would not take is dropped, and so is an instruction with no words');
  q.need('new:open').click();
  same(boxNow(q).count, '5', 'a stored count the server would not take gives way to five');

  const odd = [null, 'words', 7, { id: 5, text: 'x', scope: 'all', target: null }, { id: 'e', scope: 'new', count: 2 }, { id: 'a', text: 'x', scope: 'new', target: 'x-f1', count: 3 },
    { id: 'b', text: 'x', scope: 'all', target: null, count: 3 }, { id: 'f', text: '', scope: 'new', count: { toString: 0 } }, { id: 'g', text: '', scope: 'new', count: [3] }, { id: 'h', text: '', scope: 'new', count: '2' },
    { id: 'i', text: 'x', scope: 'one', target: 5 }, { id: 'j', text: 'x', scope: 'all', target: 'x-f1' }, { id: 'k', text: 'x', scope: 'some', target: null },
    { id: 'm', text: '', scope: 'all', target: null }, { id: 'n', text: '', scope: 'new', count: 99 },
    { id: '', text: 'x', scope: 'all', target: null }, { id: 'p', text: 'x', scope: 'one', target: '' }, { id: 'q', text: '  ', scope: 'all', target: null },
    { id: 'c', text: 'shorter', scope: 'all', target: null }, { id: 'd', text: '', scope: 'new', count: 2 }, { id: 'l', text: 'harder', scope: 'one', target: 'x-f1', count: null },
    { id: 'note-2-0', text: 'Add two harder ones', scope: 'all', target: null, count: null }, { id: 'note-3-0', text: 'Fix the date', scope: 'all', target: null, count: null, refused: 'Not now.' }];
  const o = streamPage({ store: new Map([['evalstudio:stream:/p/a', JSON.stringify({ count: { toString: 0 }, filter: 'kept', outbox: odd })]]) });
  await o.start([row('f1')]);
  const went = () => o.to('/api/studio/say').map((call) => call.body);
  same([went(), stripLines(o)], [[{ id: 'c', text: 'shorter', scope: 'all', target: null }],
    ['Fix the date | Not sent. | Try again Dismiss', 'Add two harder ones | Waiting to be sent.', 'harder | Waiting to be sent.', '2 new examples | Waiting to be sent.', 'shorter | Sending…']],
    'a stored entry that is no instruction, or whose parts do not fit its scope, is dropped alone: the ones after it still go out, as they were typed');
  same(o.need('filter:kept').attrs['aria-pressed'], 'true', 'and a stored count that cannot be read costs the page none of its other choices');
  o.answer(o.to('/api/studio/say')[0], 202, streamOf('t2', [row('f1')], { said: [saidOf('c', 'queued', { text: 'shorter', scope: 'all', target: null, family: null })] }));
  await settle();
  o.answer(o.to('/api/studio/say')[1], 202, streamOf('t3', [row('f1')], { said: [saidOf('d', 'queued', { text: '', scope: 'new', target: null, family: null, count: 2 })] }));
  await settle();
  o.answer(o.to('/api/studio/say')[2], 202, streamOf('t4', [row('f1')], { said: [saidOf('l', 'queued', { text: 'harder' })] }));
  await settle();
  same(went().slice(1), [{ id: 'd', text: '', scope: 'new', target: null, count: 2 }, { id: 'l', text: 'harder', scope: 'one', target: 'x-f1' }, { id: 'note-2-0', text: 'Add two harder ones', scope: 'all', target: null }],
    'each one after it goes out whole when its turn comes, a note that was run too, and the refused one waits');
});

check('a request for new examples reads as its count on every line, and one that failed goes back into the box with its count', async () => {
  const rows = [row('f1')];
  const asked = (id, state, more = {}) => saidOf(id, state, { text: '', scope: 'new', target: null, family: null, count: 4, ...more });
  const p = streamPage();
  await p.start(rows, { said: [asked('s1', 'landed', { added: 3, left_out: 1, say: 'The model wrote 3 of the 4 examples you asked for.', undo: true, ended: '2026-01-01T00:00:01Z' })] });
  same(stripLines(p), ['4 new examples | Done. 3 added. | Undo'], 'a request with no words is named by its count');
  same(classed(p.main, 'stream-said-more').map((one) => one.textContent), ['The model wrote 3 of the 4 examples you asked for. 1 of the new examples is under Left out.'], 'under it, what the expert has to know');
  same(classed(p.main, 'sr-only').at(-1).textContent, 'Your request for 4 new examples. Done. 3 added. 1 of the new examples is under Left out.', 'what a screen reader hears');
  const lost = streamPage();
  await lost.start(rows, { said: [asked('s9', 'landed', { added: 4, failed: 1, undo: true, ended: '2026-01-01T00:00:01Z' })] });
  same(classed(lost.main, 'stream-said-more').map((one) => one.textContent), ['1 answer of the model could not be used, so a new example may be missing or may not have been checked.'], 'under a request with a lost answer of the model, the line says so');

  const made = (family, by) => row(family, 'check', { changed: { by, how: 'added', say: '', before: null, undo: true } });
  const set = [row('f1'), row('f2', 'check', { changed: rewritten('s8', example('f2')) }), made('f5', 's0'), made('f3', 's1'), made('f4', 's1'), made('f6', 's8')];
  const lineOf = async (said) => {
    const page = streamPage();
    await page.start(set, { said: [said] });
    return [page, stripLines(page)[0]];
  };
  const [o, two] = await lineOf(asked('s1', 'landed', { added: 2, undo: true }));
  same(
    [two, (await lineOf(asked('s0', 'landed', { added: 1, count: 1, undo: true })))[1], (await lineOf(asked('s1', 'undone', { added: 2 })))[1], (await lineOf(asked('s7', 'landed', { added: 2, undo: true })))[1],
      (await lineOf(saidOf('s8', 'landed', { changed: 1, undo: true })))[1]],
    ['4 new examples | Done. 2 added. | Open the first Undo', '1 new example | Done. 1 added. | Open it Undo', '4 new examples | Undone.', '4 new examples | Done. 2 added. | Undo', 'Make this harder | on f1 | Done. 1 example changed. | Undo'],
    'a line whose new examples are in the list offers to open the first of them, and no other line does',
  );
  const [w, whole] = await lineOf(saidOf('s8', 'landed', { scope: 'all', target: null, family: null, changed: 1, added: 1, undo: true }));
  w.need('said:first:s8').click();
  await settle();
  same([whole, w.find('row:f6').attrs['aria-current']], ['Make this harder | on the whole set | Done. 1 example changed, 1 added. | Open it Undo', 'true'],
    'an instruction on the whole set that added one opens the one it added, and not one it rewrote');
  o.dom.scrolls.length = 0;
  o.need('said:first:s1').click();
  await settle();
  same([o.find('row:f3').attrs['aria-current'], o.dom.scrolls.filter((one) => one.how).map((one) => one.el.attrs['data-fid'])], ['true', ['row:f3']],
    'it opens the first example the request added and brings it into view in the list');
  const [g] = await lineOf(asked('s1', 'landed', { added: 2, undo: true }));
  g.hand(studioOf({ stream: 't2' }));
  await settle();
  g.answer(g.to('/api/studio/stream').at(-1), 200, streamOf('t2', set.filter((one) => one.family !== 'f3'), { said: [asked('s1', 'landed', { added: 2, undo: true })] }));
  await settle();
  g.need('said:first:s1').click();
  await settle();
  same([g.find('row:f3'), g.find('row:f4').attrs['aria-current']], [null, 'true'], 'when its first example left the set and the line reads the same, the button opens the first one the list holds now');

  const store = new Map();
  const q = streamPage({ store });
  await q.start(rows, { said: [asked('s2', 'failed', { text: 'playoff ones', count: 9, say: 'The model gave no answer.', ended: '2026-01-01T00:00:01Z' })] });
  same(stripLines(q), ['playoff ones | as 9 new examples | It did not work. | Put it back in the box'], 'a failed request');
  same(classed(q.main, 'sr-only').at(-1).textContent, 'Your request for 9 new examples, “playoff ones”. It did not work.', 'as a screen reader hears it');
  q.need('said:again:s2').click();
  same([boxNow(q).pressed, boxNow(q).count, q.box.value, boxNow(q).send, q.active() === q.box], [['new'], '9', 'playoff ones', ['Generate 9 examples', true], true], 'Put it back in the box brings the request back whole');
  setCount(q, '3');
  q.need('said:again:s2').click();
  same([boxNow(q).count, q.box.value, q.seen.toasts], ['9', 'playoff ones', []], 'pressed again while the box holds its words, it brings the request back as it was');
  const stored = JSON.parse(store.get('evalstudio:stream:/p/a'));
  same([stored.count, stored.draft, stored.scope], ['9', 'playoff ones', 'one'], 'what came back is stored like what the expert types: the count and the words, and never the request itself');
});

check('an instruction goes back into the box as what it was, with its scope and its example, and never into a box that holds other words', async () => {
  const rows = [row('f1'), row('f2', 'kept')];
  const failed = (id, more = {}) => saidOf(id, 'failed', { say: 'The model gave no answer.', ended: '2026-01-01T00:00:01Z', ...more });
  const boxOf = (page) => [boxNow(page).pressed, boxNow(page).count, page.box.value, page.open()];

  // About one example: it comes back about that example, which is opened.
  const r = streamPage();
  await r.start([row('f1'), row('f2', 'kept', { id: 'x-f2b' })], { said: [failed('s3', { target: 'x-f2', family: 'f2' })] });
  r.need('scope:all').click();
  r.need('new:open').click();
  r.need('said:again:s3').click();
  await settle();
  same(boxOf(r), [['one'], null, 'Make this harder', ['row:f2']], 'an instruction about one example comes back about that example, though the box was about the whole set before it asked for new examples');
  same(r.to('/api/studio/say').length, 0, 'and nothing is sent until the expert sends it');
  r.box.fire('keydown', { key: 'Enter' });
  await settle();
  same(r.to('/api/studio/say').map((call) => call.body), [{ id: 'id-1', text: 'Make this harder', scope: 'one', target: 'x-f2b' }],
    'sent again, it goes out about the example it was about, under the id the example has now that it was edited');

  // About the whole set: it comes back about the whole set.
  const w = streamPage();
  await w.start(rows, { said: [saidOf('s4', 'stopped', { scope: 'all', target: null, family: null, text: 'Rewrite them for a rookie referee', ended: '2026-01-01T00:00:01Z' })] });
  w.need('said:again:s4').click();
  same(boxOf(w), [['all'], null, 'Rewrite them for a rookie referee', ['row:f1']], 'an instruction for the whole set comes back for the whole set, though the box was about one example');

  // An example that is gone: the words come back about one example, and never as a request for new examples.
  const gone = streamPage();
  await gone.start(rows, { said: [failed('s5', { target: 'x-f9', family: null })] });
  gone.need('new:open').click();
  gone.need('said:again:s5').click();
  same(boxOf(gone), [['one'], null, 'Make this harder', ['row:f1']], 'the words of an instruction whose example is gone come back about one example');

  // A box that holds other words is left as it is, and the page says why.
  const held = 'The box holds other words. Send them or empty the box, then put this back.';
  const q = streamPage();
  await q.start(rows, { said: [failed('s2', { text: '', scope: 'new', target: null, family: null, count: 9 })] });
  q.box.type('make the answer shorter');
  q.need('said:again:s2').click();
  same([boxOf(q), q.seen.toasts], [[['one'], null, 'make the answer shorter', ['row:f1']], [held]], 'a request for new examples does not come back into a box that holds other words: the page says so and changes nothing');
  const t = streamPage();
  await t.start(rows, { said: [failed('s3', { target: 'x-f2', family: 'f2' })] });
  t.need('new:open').click();
  t.box.type('late-game ones');
  t.need('said:again:s3').click();
  same([boxOf(t), t.seen.toasts], [[['new'], '5', 'late-game ones', ['row:f1']], [held]], 'and an instruction about an example does not come back into a request for new examples that has words');

  // Words that read like a suggestion are words too: the expert may have typed them.
  const u = streamPage();
  await u.start(rows, { said: [failed('s2', { text: '', scope: 'new', target: null, family: null, count: 9 })] });
  u.box.type('Shorter');
  u.need('said:again:s2').click();
  same([boxOf(u), u.seen.toasts], [[['one'], null, 'Shorter', ['row:f1']], [held]], 'words that read like a suggestion of the scope the box is in stay in the box too');
  u.box.value = '';
  u.box.fire('input');
  u.need('said:again:s2').click();
  u.need('said:again:s2').click();
  same([boxOf(u), u.seen.toasts], [[['new'], '9', '', ['row:f1']], [held]], 'into an empty box the request comes back, and putting it back twice changes nothing more');

  // Dismiss: the words of an instruction the server refused come back the same way.
  const d = streamPage();
  await d.start(rows);
  d.box.type('make this harder');
  d.box.fire('keydown', { key: 'Enter' });
  await settle();
  d.answer(d.to('/api/studio/say')[0], 422, { say: 'Not now.' });
  await settle();
  d.find('row:f2').click();
  await settle();
  d.need('scope:all').click();
  d.need('new:open').click();
  d.need('outbox:drop:id-1').click();
  await settle();
  same(boxOf(d), [['one'], null, 'make this harder', ['row:f2']], 'the words of a dismissed instruction about an example come back about one example, the open one, and not as a request for new examples');

  // Esc in the box gives the request up first, also while a list is open over the strip.
  const e = streamPage();
  await e.start(rows, { said: [failed('s2', { text: '', scope: 'new', target: null, family: null, count: 9 }), saidOf('s6', 'landed', { changed: 1, ended: '2026-01-01T00:00:02Z' })] });
  e.need('more:earlier').click();
  e.need('said:again:s2').click();
  same([boxNow(e).pressed, e.press(e.box, 'Escape').defaultPrevented, boxNow(e).pressed, Boolean(e.find('more:close'))], [['new'], true, ['one'], true], 'Esc in the box gives the request up and leaves the open list as it is');
  same([e.press(e.box, 'Escape').defaultPrevented, Boolean(e.find('more:close'))], [true, false], 'and Esc again closes the list');
});

check('before the examples are read nothing is sent, so words about one example never go out on the whole set', async () => {
  const stored = () => new Map([['evalstudio:stream:/p/a', JSON.stringify({ scope: 'one', draft: 'make this harder', open: 'f2' })]]);
  const p = streamPage({ store: stored() });
  p.stream.show(p.main);
  p.hand(studioOf());
  await settle();
  const box = p.need('say');
  same([box.value, box.disabled, p.need('say:send').disabled], ['make this harder', false, true], 'the model is known and the examples are not: the words wait in the box, and Send is off');
  box.fire('keydown', { key: 'Enter' });
  p.need('say:send').click();
  await settle();
  same([p.to('/api/studio/say').length, box.value], [0, 'make this harder'], 'Enter and the button send nothing');
  p.answer(p.to('/api/studio/stream')[0], 200, streamOf('t1', [row('f1'), row('f2')]));
  await settle();
  same([boxNow(p).pressed, p.open(), p.need('say:send').disabled], [['one'], ['row:f2'], false], 'once the examples are read, the box is about the example that was open, and Send is on');
  p.need('say:send').click();
  await settle();
  same(p.to('/api/studio/say').map((call) => call.body), [{ id: 'id-1', text: 'make this harder', scope: 'one', target: 'x-f2' }], 'the words go out about that example, with no other click');

  const q = streamPage({ store: stored() });
  q.stream.show(q.main);
  q.hand(studioOf());
  await settle();
  q.need('new:open').click();
  same([q.need('say:send').textContent, q.need('say:send').disabled], ['Generate 5 examples', true], 'the button that generates is off too');
  q.need('say:send').click();
  q.need('say').fire('keydown', { key: 'Enter' });
  await settle();
  same(q.to('/api/studio/say').length, 0, 'and a request for new examples does not go out either');
});

check('before the model and the examples are read, a line that was not sent can be neither dismissed nor sent again', async () => {
  const refused = { id: 'r1', text: '', scope: 'new', target: null, count: 8, refused: 'Not now.' };
  const note = { id: 'note-1-0', text: 'Fix the date', scope: 'one', target: 'x-f1', count: null, refused: 'Not now.' };
  const waiting = { id: 'w1', text: 'late-game ones', scope: 'new', target: null, count: 3 };
  const p = streamPage({ store: new Map([['evalstudio:stream:/p/a', JSON.stringify({ open: 'f2', outbox: [refused, note, waiting] })]]) });
  p.stream.show(p.main);
  await settle();
  const off = () => ['outbox:drop:r1', 'outbox:again:r1', 'outbox:drop:note-1-0'].map((fid) => p.need(fid).disabled);
  const state = () => [stripLines(p).length, p.need('say').value, p.to('/api/studio/say').length];
  same(off(), [true, true, true], 'nothing is read yet: the buttons of the lines are off');
  p.need('outbox:drop:r1').click();
  p.need('outbox:again:r1').click();
  same(state(), [3, '', 0], 'a click then loses no request and sends nothing');
  p.hand(studioOf());
  await settle();
  same(off(), [true, true, true], 'the model is known and the examples are not: the buttons are still off');
  p.need('outbox:drop:note-1-0').click();
  p.need('outbox:drop:r1').click();
  p.need('outbox:again:r1').click();
  same(state(), [3, '', 0], 'a note is not turned into words in the box, and the request behind a refused one is not sent early');
  // The first read lists the request that waited: the app has it, so it is never sent again.
  p.answer(p.to('/api/studio/stream')[0], 200, streamOf('t1', [row('f1'), row('f2')], {
    offers: [{ id: 'note-1-0', text: 'Fix the date', scope: 'one', target: 'x-f1', count: null }],
    said: [saidOf('w1', 'queued', { text: 'late-game ones', scope: 'new', target: null, family: null, count: 3 })],
  }));
  await settle();
  same([off(), p.to('/api/studio/say').length], [[false, false, false], 0], 'once both are read the buttons are on, and what the app already has was not sent');
  p.need('outbox:drop:note-1-0').click();
  same([p.need('say').value, Boolean(p.find('outbox:drop:note-1-0')), Boolean(p.find('more:notes'))], ['', false, true], 'a dismissed note stays in its list and puts no words in the box');
  p.need('outbox:drop:r1').click();
  same([boxNow(p).pressed, boxNow(p).count, p.need('say').value], [['new'], '8', ''], 'and the dismissed request comes back as a request for 8 new examples');
});

check('a request for new examples that the server refused can be dismissed back into the box, and with no model the button says why nothing can be sent', async () => {
  const p = streamPage();
  await p.start([row('f1')]);
  p.need('new:open').click();
  setCount(p, '6');
  p.box.type('corner threes');
  p.box.fire('keydown', { key: 'Enter' });
  await settle();
  p.answer(p.to('/api/studio/say')[0], 422, { say: 'Not now.' });
  await settle();
  same(stripLines(p), ['corner threes | as 6 new examples | Not sent. | Try again Dismiss'], 'the refused request');
  p.need('new:open').click();
  setCount(p, '2');
  p.need('outbox:drop:id-1').click();
  same([boxNow(p).pressed, boxNow(p).count, p.box.value], [['new'], '6', 'corner threes'], 'Dismiss puts the request back into the box, with its count');
  p.press(p.box, 'Escape');
  same(boxNow(p).pressed, ['one'], 'and Esc still gives the scope from before the request back');
  p.need('new:open').click();
  p.box.type(' and more');
  p.box.fire('keydown', { key: 'Enter' });
  await settle();
  p.answer(p.to('/api/studio/say')[1], 422, { say: 'Not now.' });
  await settle();
  p.need('scope:all').click();
  p.need('outbox:drop:id-2').click();
  same([boxNow(p).pressed, boxNow(p).count], [['new'], '6'], 'dismissed while the box is about the whole set, the request brings its own scope back');
  p.find('row:f1').click();
  await settle();
  same(boxNow(p).pressed, ['all'], 'and leaves to the scope the box had');

  const off = { connected: false, label: '', why_not: 'The app was started without a model command.' };
  const q = streamPage();
  await q.start([row('f1')], {}, studioOf({ model: off }));
  q.need('new:open').click();
  same([boxNow(q).pressed, boxNow(q).send, q.need('new:count').disabled, q.box.disabled], [['new'], ['Generate 5 examples', false], true, true], 'with no model the request can be looked at and not sent');
  same(classed(q.main, 'stream-off').map((one) => one.textContent), ['The app was started without a model command. You can still edit the text and judge each example.'], 'and the page says why, in place of the suggestions');
});

check('a set with no examples says how to get some, and the request for new examples works there', async () => {
  const p = streamPage();
  await p.start([]);
  const none = (page) => [classed(page.main, 'empty').map((one) => one.textContent), classed(page.main, 'stream-rows')[0].textContent];
  same(none(p), [['No example is openThis set has no examples yet. Press Generate new examples, say how many, and the model writes them.'], 'This set has no examples yet. Press Generate new examples, say how many, and the model writes them.'],
    'what the page says in place of an example, and in place of the list');
  same([p.find('scope:one').disabled, p.find('scope:new').disabled, boxNow(p).pressed], [true, false, ['all']], 'with nothing to open, the box is about the whole set');
  same(p.main.querySelectorAll('[data-fid]').filter((one) => one.dataset.fid.startsWith('suggest:')).length, 0, 'a set with no examples has no suggestion about its examples');
  p.need('new:open').click();
  same([boxNow(p).say, boxNow(p).send], ['Adds 5 new examples.', ['Generate 5 examples', true]], 'the request names no set to leave alone');
  same(p.main.querySelectorAll('[data-fid]').filter((one) => one.dataset.fid.startsWith('suggest:')).length, 0, 'and the request has none either');
  const off = streamPage();
  await off.start([], {}, studioOf({ model: { connected: false, label: '', why_not: 'The app was started without a model command.' } }));
  same(none(off), [['No example is openThis set has no examples yet. No model is connected, so the app cannot write any.'], 'This set has no examples yet. No model is connected, so the app cannot write any.'],
    'with no model the page does not promise examples');
  p.need('say:send').click();
  await settle();
  same(p.to('/api/studio/say').map((call) => call.body), [{ id: 'id-1', text: '', scope: 'new', target: null, count: 5 }], 'the button sends it');
  same(boxNow(p).pressed, ['all'], 'and the box is about the whole set again');
});

// A check that waits for an answer nobody sends would end the run with no word about it.
let waiting = null;
process.on('exit', () => waiting && console.log(`FAIL  ${waiting}\n      the check never finished`));

for (const [name, work] of checks) {
  waiting = name;
  try {
    await work();
    console.log(`ok    ${name}`);
  } catch (error) {
    failed += 1;
    console.log(`FAIL  ${name}\n      ${error.message}`);
  }
  waiting = null;
}
console.log(failed ? `${failed} of ${checks.length} checks failed` : `${checks.length} checks passed`);
process.exit(failed ? 1 : 0);
