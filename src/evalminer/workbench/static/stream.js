'use strict';

// The one stream of an eval set: every example in one list, the open one beside it, and one box at the bottom
// that takes an instruction for the model. docs/workbench/studio/STREAM.md is the design. The file gives the
// page one name and nothing else, and nothing in it runs for a mined run.
const Stream = (() => {
  const { h, fill, table, count } = StudioKit;

  const POLL_MS = 1000;
  // After a read that failed the page waits this long, then twice as long each time, up to RETRY_MS.
  const RETRY_MS = 5000;
  // The same ceiling the server holds for one instruction.
  const SAY_CHARS = 2000;
  // The most new examples one request asks for, as the server holds it, and what the count field starts with.
  const NEW_MOST = 40;
  const NEW_FIRST = '5';
  // Two texts with more word pairs than this are shown as one text struck out and one text added.
  const DIFF_CELLS = 4_000_000;

  const STATE = table({ check: 'To check', kept: 'Kept', out: 'Left out' });
  const TONE = table({ check: 'wait', kept: 'in', out: 'out' });
  const FILTERS = table({ all: 'All', check: 'To check', kept: 'Kept', out: 'Left out' });
  // A set with no examples gets them from the model, in two steps. With no model the page promises none.
  const noneYet = (connected) =>
    connected ? 'This set has no examples yet. Press Generate new examples, say how many, and the model writes them.' : 'This set has no examples yet. No model is connected, so the app cannot write any.';
  const NONE_SHOWN = table({
    check: 'No example is waiting for you to check.',
    kept: 'You have not kept an example yet.',
    out: 'No example is left out.',
  });
  const FIELDS = table({ title: 'Title', input: 'Question', answer: 'Answer', points: 'Grading points' });
  const SUGGEST = table({
    one: ['Make this harder', 'Shorter', 'Make the answer more precise'],
    all: ['Add 5 harder ones', 'Make every answer shorter', 'Make them all harder'],
    new: ['Harder than the ones in the set', 'Cases the set does not cover yet', 'More like the ones I kept'],
  });
  const UNFINISHED = ['queued', 'running', 'ready'];
  // The lists that open over the strip, each behind its count.
  const MORE = table({
    notes: 'Notes you wrote earlier. Run one as an instruction, or dismiss it.',
    earlier: 'Your earlier instructions, newest first.',
    prefs: 'The model keeps these in mind for every later instruction.',
  });
  const KEPT_BEFORE = 'You kept the earlier text. This text is new, so it waits for your check.';
  const LOST = 'The app does not answer. The page keeps trying. What you typed is still here.';
  const MOVED = 'This example changed while you typed. Your text is still here.';
  const NOW = table({ title: 'The title now', input: 'The question now', answer: 'The answer now', points: 'The grading points now' });

  // ---- words. Everything down to `mount` is pure, and tests/studio/page/check.mjs runs it as it is.

  const tokens = (text) => text.match(/\s+|\S+/g) ?? [];

  // The longest run of words both texts share, walked from the start: [op, word] for each word of either text.
  function steps(x, y) {
    const [n, m] = [x.length, y.length];
    if (!n || !m || n * m > DIFF_CELLS) return [['del', x.join('')], ['ins', y.join('')]];
    const wide = m + 1;
    const shared = new Uint16Array((n + 1) * wide);
    for (let i = n - 1; i >= 0; i -= 1) {
      for (let j = m - 1; j >= 0; j -= 1) {
        shared[i * wide + j] = x[i] === y[j] ? shared[(i + 1) * wide + j + 1] + 1 : Math.max(shared[(i + 1) * wide + j], shared[i * wide + j + 1]);
      }
    }
    const out = [];
    let [i, j] = [0, 0];
    while (i < n && j < m) {
      if (x[i] === y[j]) {
        out.push(['same', x[i]]);
        i += 1;
        j += 1;
      } else if (shared[(i + 1) * wide + j] >= shared[i * wide + j + 1]) {
        out.push(['del', x[i]]);
        i += 1;
      } else {
        out.push(['ins', y[j]]);
        j += 1;
      }
    }
    return [...out, ...x.slice(i).map((word) => ['del', word]), ...y.slice(j).map((word) => ['ins', word])];
  }

  // What changed between two texts, word by word and in reading order: [{ op: 'same' | 'del' | 'ins', text }].
  // The texts of the 'same' and 'del' parts give `before` back, those of 'same' and 'ins' give `after`.
  function wordDiff(before, after) {
    const [a, b] = [tokens(before), tokens(after)];
    let head = 0;
    while (head < a.length && head < b.length && a[head] === b[head]) head += 1;
    let tail = 0;
    while (tail < a.length - head && tail < b.length - head && a[a.length - 1 - tail] === b[b.length - 1 - tail]) tail += 1;
    const out = [];
    const push = (op, text) => {
      if (!text) return;
      const last = out[out.length - 1];
      if (last?.op === op) last.text += text;
      else out.push({ op, text });
    };
    push('same', a.slice(0, head).join(''));
    for (const [op, text] of steps(a.slice(head, a.length - tail), b.slice(head, b.length - tail))) push(op, text);
    push('same', a.slice(a.length - tail).join(''));
    return runs(out);
  }

  // Two sentences with no word in common still share their spaces, and would read as a row of single words
  // struck out and added. A gap between two changes goes with them, so the old text reads whole, then the new.
  function runs(parts) {
    const out = [];
    let run = null;
    const end = () => {
      if (run?.del) out.push({ op: 'del', text: run.del });
      if (run?.ins) out.push({ op: 'ins', text: run.ins });
      run = null;
    };
    const moved = (part) => part !== undefined && part.op !== 'same';
    parts.forEach((part, at) => {
      const gap = part.op === 'same' && !part.text.trim() && moved(parts[at - 1]) && moved(parts[at + 1]);
      if (part.op === 'same' && !gap) {
        end();
        out.push(part);
        return;
      }
      run ??= { del: '', ins: '' };
      if (part.op !== 'ins') run.del += part.text;
      if (part.op !== 'del') run.ins += part.text;
    });
    end();
    return out;
  }

  // The grading points before and after, point by point in order. A point only one side has is all struck out
  // or all new.
  const pointsDiff = (before, after) => Array.from({ length: Math.max(before.length, after.length) }, (_, at) => wordDiff(before[at] ?? '', after[at] ?? ''));

  // How many new examples the count field asks for, or null when it holds no whole number the server takes.
  // Only text and whole numbers are read, so a value of any other kind is no count and breaks nothing.
  function countOf(value) {
    const text = typeof value === 'string' ? value.trim() : Number.isInteger(value) ? String(value) : '';
    const n = /^\d+$/.test(text) ? Number(text) : 0;
    return n >= 1 && n <= NEW_MOST ? n : null;
  }

  // An instruction read back from the store, or null when it is not one the page writes. Every one has an id.
  // A request for new examples has a whole count, names no example and may have no words. An instruction about
  // one example has its words and the id of its example, and one about the whole set has its words and names
  // none. Words that are only spaces are no words.
  function storedSay(say) {
    if (typeof say?.id !== 'string' || !say.id || typeof say.text !== 'string') return null;
    const { id, text } = say;
    if (say.scope === 'new') return say.target == null && Number.isInteger(say.count) && countOf(say.count) !== null ? { id, text, scope: 'new', target: null, count: say.count } : null;
    if (!text.trim() || say.count != null) return null;
    if (say.scope === 'one') return typeof say.target === 'string' && say.target ? { id, text, scope: 'one', target: say.target } : null;
    if (say.scope === 'all') return say.target == null ? { id, text, scope: 'all', target: null } : null;
    return null;
  }

  const newOnes = (n) => count(n, 'new example', 'new examples');

  // What an instruction may change, said before the expert sends it. Scope "all" reaches every example in the
  // set, the kept ones too, so the sentence counts them. Scope "new" adds `asked` examples and changes none.
  function scopeWords(scope, rows, open, asked = null) {
    if (scope === 'one') return open ? `Changes only: ${open.example.title}` : 'Open an example to change only that one.';
    const inSet = rows.filter((row) => row.state !== 'out');
    if (scope === 'new') {
      if (asked === null) return `Choose how many to add, from 1 to ${NEW_MOST}.`;
      const stay = inSet.length === 1 ? ' The 1 example in the set stays as it is.' : inSet.length ? ` The ${inSet.length} examples in the set stay as they are.` : '';
      return `Adds ${newOnes(asked)}.${stay}`;
    }
    const kept = inSet.filter((row) => row.state === 'kept').length;
    if (!inSet.length) return 'The set has no examples. The model can add some.';
    const all = inSet.length === 1 ? 'Changes the 1 example in the set' : `Changes all ${inSet.length} examples in the set`;
    return `${all}${kept ? `, including the ${kept} you kept` : ''}.`;
  }

  const stateWords = (row) => STATE[row.state];

  function filterCounts(rows) {
    const of = (state) => rows.filter((row) => row.state === state).length;
    return { all: rows.length, check: of('check'), kept: of('kept'), out: of('out') };
  }

  // The rows a filter shows. The open example stays listed after a judgement moved it out of the filter.
  const shown = (rows, filter, open) => rows.filter((row) => filter === 'all' || row.state === filter || row.family === open);

  // An example keeps its family through an edit and a rewrite, so the open one is found by it.
  const openRow = (rows, family) => rows.find((row) => row.family === family) ?? null;

  // The listed row after the open one (`by` 1) or before it (-1), in the order of the whole set.
  function neighbour(rows, list, family, by) {
    const at = rows.findIndex((row) => row.family === family);
    const ahead = list.filter((row) => rows.indexOf(row) > at);
    const behind = list.filter((row) => rows.indexOf(row) < at);
    return (by > 0 ? ahead[0] : behind[behind.length - 1]) ?? null;
  }

  // What became of one instruction, in a few words. `saidNotes` has what goes under it.
  function saidWords(said) {
    if (said.state === 'queued') return 'Waiting its turn.';
    if (said.state === 'running') return said.of > 1 ? `Working. ${said.done} of ${said.of} done.` : 'Working.';
    if (said.state === 'ready') return 'Done. Putting it into the set.';
    if (said.state === 'answered') return said.scope === 'new' ? 'Nothing was added.' : 'Answered. Nothing changed.';
    if (said.state === 'failed') return 'It did not work.';
    if (said.state === 'stopped') return 'Stopped.';
    if (said.state === 'undone') return 'Undone.';
    const parts = [
      said.changed ? count(said.changed, 'example changed', 'examples changed') : '',
      said.added ? `${said.added} added` : '',
      said.dropped ? `${said.dropped} left out` : '',
    ].filter(Boolean);
    return parts.length ? `Done. ${parts.join(', ')}.` : 'Done.';
  }

  // What the expert has to know about the examples a landed instruction touched, beyond the model's own line.
  // A kept example that a model rewrote is to check again, and the counts on the page would move with no word
  // of why.
  function saidNotes(said) {
    if (said.state !== 'landed') return [];
    return [
      said.unkept ? count(said.unkept, 'example you had kept is back in To check, because its text is new.', 'examples you had kept are back in To check, because their text is new.') : '',
      said.skipped ? `${count(said.skipped, 'example was skipped because it was', 'examples were skipped because they were')} changed or judged meanwhile.` : '',
      said.left_out ? count(said.left_out, 'of the new examples is under Left out.', 'of the new examples are under Left out.') : '',
      // For a request for new examples the answer may have been one that writes them or one that checks them.
      said.failed
        ? `${count(said.failed, 'answer of the model', 'answers of the model')} could not be used, ${
            said.scope === 'new' ? 'so a new example may be missing or may not have been checked.' : 'so some examples were not changed. Look at what changed before you send it again.'
          }`
        : '',
    ].filter(Boolean);
  }

  // When an instruction ended. One that carries no time counts by its place in the list.
  function endedAt(one) {
    const at = Date.parse(one.ended ?? '');
    return Number.isNaN(at) ? -Infinity : at;
  }

  // What the strip over the box shows at once: every instruction that is not finished and the one that ended
  // last, newest first. A slow instruction can end after one that was typed later, so the one that ended last
  // is found by its time and not by its place. The finished ones before it are `earlier`, one click away.
  function stripOf(said) {
    const order = [...said].reverse();
    const finished = order
      .filter((one) => !UNFINISHED.includes(one.state))
      .map((one, at) => [one, at])
      .sort(([a, i], [b, j]) => endedAt(b) - endedAt(a) || i - j)
      .map(([one]) => one);
    const last = finished[0] ?? null;
    return { now: order.filter((one) => one === last || UNFINISHED.includes(one.state)), last, earlier: finished.slice(1) };
  }

  function changedWords(changed) {
    if (changed.how === 'edited') return 'You edited this.';
    if (changed.how === 'restored') return 'This is the earlier text, brought back.';
    const lead = changed.how === 'added' ? 'Added' : 'Changed';
    if (!changed.say) return `${lead}.`;
    // Words that end a sentence of their own end this one too.
    return `${lead} from your words “${changed.say}”${/[.!?]$/.test(changed.say) ? '' : '.'}`;
  }

  const textOf = (example, field) => (field === 'points' ? example.points.join('\n') : example[field]);
  // What an editor works on: one example as it was when the editor opened. A save names this row and sends this
  // text with the one field changed, so the expert's keep never lands on text they were not shown.
  const snapOf = (row) => ({ id: row.id, family: row.family, title: row.example.title, input: row.example.input, answer: row.example.answer, points: row.example.points });
  // What the expert typed, as the server takes it: one grading point on each line.
  const typed = (field, value) => (field === 'points' ? value.split('\n').map((point) => point.trim()).filter(Boolean) : value.trim());
  const sameText = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  const sorry = (data, status) => (typeof data?.say === 'string' ? data.say : `The app could not do that (error ${status}).`);

  // What a region shows, with what its boxes hold. Two drawings with the same mark look the same.
  const sig = (el) => `${el.innerHTML}\n${[...el.querySelectorAll('select, input, textarea')].map((control) => control.value).join('\n')}`;

  // ---- the page
  //
  // `deps` is what the workbench page lends: { base, call, uuid, toast, keepFocus, focusFid, card, judge, studio,
  // readStudio, stopJob, hold, landed, present }. `judge` gives { under, bar }: what goes under the text of the
  // open example and what goes in the bar that judges it. `readStudio` reads the studio view and gives whether
  // it came: a view is handed to `take`, and a read that failed is told to `lost`. The stream owns one element
  // that is made once and never made again, so the box and an open editor keep their text, caret and focus
  // through every poll, landing and redraw. Each region inside it is drawn again only when what it shows changed.
  function mount(deps) {
    const st = {
      view: null, // the StreamView on screen
      studio: null, // the StudioView that was handed over last
      error: '',
      open: null, // the family of the open example
      at: 0, // where the open example is in the list, to stay near it when it leaves
      filter: 'all',
      scope: 'one', // 'one', 'all', or 'new' while the box asks for new examples
      back: 'one', // the scope the box returns to when it stops asking for new examples
      seen: new Set(), // rows whose change the expert has looked at
      diffs: new Set(), // rows whose before and after the expert asked to see
      editors: new Map(), // family and field -> { key, family, field, el, snap, error, saving, sent }
      outbox: [], // { say, sending, down, refused }: what the server has not said it has, in the order it was typed
      doing: new Map(), // the id a button acts on -> { busy, error }
      card: { id: null, data: null, status: 'idle', error: '', ticket: 0, stamp: 0 },
      sent: 0, // every request that answers with a stream view is numbered, and an older answer never replaces a newer one
      taken: 0,
      reading: null,
      asked: '',
      landing: false,
      rested: false,
      timer: 0,
      fails: 0, // reads that failed in a row. Above zero the page has lost the server, and the timer asks again
      said: '', // what the server said when it answered a read with an error
      more: null, // the list that is open over the strip: a name of MORE, or null
      tags: false, // the tag boxes are open, when they have no room beside the two buttons
      heldFid: null,
    };
    const sigs = new WeakMap();
    let edits = Promise.resolve();
    let newNote = null; // where the note of an editor came on screen, until the draw that brought it ends

    const storeKey = `evalstudio:stream:${deps.base}`;
    let draft = '';
    let many = NEW_FIRST;
    try {
      const saved = JSON.parse(localStorage.getItem(storeKey)) ?? {};
      if (saved.filter in FILTERS) st.filter = saved.filter;
      if (saved.scope === 'all') st.scope = 'all';
      if (countOf(saved.count) !== null) many = String(countOf(saved.count));
      if (typeof saved.open === 'string') st.open = saved.open;
      st.seen = new Set(saved.seen ?? []);
      st.diffs = new Set(saved.diffs ?? []);
      if (typeof saved.draft === 'string') draft = saved.draft.slice(0, SAY_CHARS);
      // What was sent and never answered before the page was closed goes out again, under the ids it had.
      // What the server refused is still refused, and waits for the expert as before.
      for (const say of Array.isArray(saved.outbox) ? saved.outbox : []) {
        // An entry that is no instruction of the page is dropped alone, and the ones after it go out.
        const kept = storedSay(say);
        if (kept) st.outbox.push({ say: kept, sending: false, down: false, refused: typeof say.refused === 'string' ? say.refused : '' });
      }
    } catch {
      // No storage, or nothing readable in it. The page starts from its defaults.
    }

    function keep() {
      try {
        const outbox = st.outbox.map((one) => (one.refused ? { ...one.say, refused: one.refused } : one.say));
        localStorage.setItem(storeKey, JSON.stringify({ filter: st.filter, scope: st.scope === 'new' ? st.back : st.scope, count: howMany.value, open: st.open, seen: [...st.seen], diffs: [...st.diffs], draft: box.value, outbox }));
      } catch {
        // The choices then last for this visit only.
      }
    }

    const box = h('textarea', {
      id: 'stream-say',
      class: 'stream-say',
      rows: '1',
      maxlength: String(SAY_CHARS),
      'data-fid': 'say',
      onkeydown: (event) => {
        if (event.key !== 'Enter' || event.shiftKey || event.isComposing) return;
        event.preventDefault();
        send();
      },
      oninput: () => typedInBox(),
    });
    // What the expert typed and did not send is still in the box after a reload.
    box.value = draft;
    // How many new examples to ask for. Like the box it is made once, so a redraw never takes it from the expert.
    const howMany = h('input', {
      id: 'stream-count',
      class: 'stream-count-box',
      type: 'number',
      min: '1',
      max: String(NEW_MOST),
      step: '1',
      inputmode: 'numeric',
      'data-fid': 'new:count',
      onkeydown: (event) => {
        if (event.key !== 'Enter' || event.shiftKey || event.isComposing) return;
        event.preventDefault();
        send();
      },
      oninput: () => {
        keep();
        update();
      },
    });
    howMany.value = many;
    const countRow = h('label', { class: 'stream-howmany', for: 'stream-count' }, 'How many', howMany);
    const region = (tag, name, attrs = {}) => h(tag, { class: `stream-${name}`, ...attrs });
    const els = {
      alert: region('div', 'alert'),
      add: region('div', 'add'),
      filters: region('div', 'filters', { role: 'group', 'aria-label': 'Which examples to list' }),
      rows: region('div', 'rows'),
      none: region('div', 'none'),
      head: region('div', 'head'),
      changed: region('div', 'changed'),
      under: region('div', 'under'),
      judge: region('div', 'judge'),
      activity: region('div', 'activity'),
      panel: region('div', 'panel', { id: 'stream-panel', role: 'group', 'aria-label': 'More about your instructions' }),
      scope: region('div', 'scope'),
      foot: region('div', 'foot'),
      heard: h('p', { class: 'sr-only', role: 'status' }),
    };
    // `noted` is the editor whose note the field shows and that was brought into view.
    const fields = table(Object.fromEntries(Object.keys(FIELDS).map((field) => [field, { body: region('div', 'field-body'), foot: region('div', 'field-foot'), noted: null }])));
    // The text of the example scrolls on its own. The bar that judges is a row under it and covers none of it.
    const read = h(
      'div',
      { class: 'stream-read' },
      els.head,
      els.changed,
      Object.entries(FIELDS).map(([field, label]) => h('div', { class: `stream-field stream-field-${field}` }, h('p', { class: 'label' }, label), fields[field].body, fields[field].foot)),
      els.under,
    );
    const detail = h('section', { class: 'stream-open', 'aria-label': 'The open example' }, read, els.judge);
    // The tag boxes of the bar, when they have no room beside the two buttons, open from this one button.
    const tagsButton = h('button', { type: 'button', class: 'btn btn-small stream-tags-open', 'aria-expanded': 'false', 'data-fid': 'judge:tags', onclick: () => toggleTags() }, 'Correct a tag');
    const root = h(
      'div',
      { class: 'stream' },
      h('h1', { class: 'sr-only' }, 'Examples'),
      els.alert,
      h('div', { class: 'stream-body' }, h('nav', { class: 'stream-list', 'aria-label': 'Examples' }, els.add, els.filters, els.rows), detail, els.none),
      h('div', { class: 'stream-dock' }, h('div', { class: 'stream-over' }, els.activity, els.panel), h('div', { class: 'stream-box' }, els.scope, box, h('div', { class: 'stream-bottom' }, countRow, els.foot))),
      els.heard,
    );

    const rowsNow = () => st.view?.rows ?? [];
    const current = () => openRow(rowsNow(), st.open);
    const model = () => deps.studio().view?.model ?? null;
    const canWrite = () => Boolean(model()?.connected);
    // What a line that was not sent may do is known once the model and the examples are read: whether the app
    // already has it, whether it is a note, and whether the box can take its words. Its buttons are off before.
    const allRead = () => Boolean(st.view && model());
    const scopeNow = (row) => (st.scope === 'new' ? 'new' : st.scope === 'one' && row ? 'one' : 'all');
    const editorKey = (family, field) => `${family}\n${field}`;
    // The editor of one field of the open example. A button of the note under an editor finds its editor when
    // it is pressed. The notes of two examples can read the same, and a region that reads the same is not
    // drawn again, so a button that held on to its editor would act on the example it was first drawn for.
    const shownEditor = (field) => st.editors.get(editorKey(st.open, field));
    const byFid = (fid) => [...root.querySelectorAll('[data-fid]')].find((el) => el.dataset.fid === fid) ?? null;

    // A region is drawn again only when what it would show differs. So a click never lands on a button that a
    // poll just replaced, and a text the expert selected or a list they opened stays as it is.
    function paint(slot, content, stamp = '') {
      const next = h('div', null, content);
      const mark = `${stamp}\n${sig(next)}`;
      if (sigs.get(slot) === mark) return false;
      sigs.set(slot, mark);
      slot.replaceChildren(...next.childNodes);
      return true;
    }

    // ---- drawing

    function update() {
      if (!root.parentNode) return;
      const active = document.activeElement;
      if (active && els.judge.contains(active) && active.dataset.fid) st.heldFid = active.dataset.fid;
      deps.keepFocus(draw);
      // A button that judges is off while its change is on its way, and an element that is off cannot hold the
      // focus. The focus goes back to it when it is on again, unless the expert went somewhere else.
      if (!st.heldFid) return;
      const lost = !document.activeElement || document.activeElement === document.body;
      if (!lost || deps.focusFid(st.heldFid) === document.activeElement || !byFid(st.heldFid)) st.heldFid = null;
    }

    function draw() {
      const rows = rowsNow();
      const row = current();
      const { error } = deps.studio();
      // The page says once that it lost the server. The words stay as they are until an answer comes, and
      // words that do not change are not said again.
      paint(els.alert, [
        st.fails
          ? h('div', { class: 'error', role: 'alert' }, h('p', null, st.said ? `${st.said} The page keeps trying.` : LOST), h('button', { type: 'button', class: 'btn', 'data-fid': 'stream:retry', onclick: retry }, 'Try now'))
          : null,
        st.error
          ? h('div', { class: 'error', role: 'alert' }, h('p', null, st.error), st.fails ? null : h('button', { type: 'button', class: 'btn', 'data-fid': 'stream:retry', onclick: retry }, 'Try again'))
          : null,
        !st.fails && error && error !== st.error ? h('p', { class: 'error', role: 'alert' }, error) : null,
      ]);
      drawList(rows);
      drawOpen(row);
      drawDock(rows, row);
      // A note that this draw brought is put inside the pane, now that every part has its new height: a text
      // above the editor that grew can have pushed the note under the edge of the pane. The line with the
      // sentence and the two buttons is what the expert has to see. The focus and the caret are not touched.
      newNote?.querySelector('.stream-moved-top')?.scrollIntoView({ block: 'nearest' });
      newNote = null;
    }

    function drawList(rows) {
      const counts = filterCounts(rows);
      // The one button that asks for new examples. It turns the box below into the place to say how many and what.
      paint(
        els.add,
        h('button', { type: 'button', class: 'btn stream-new', 'aria-pressed': String(st.scope === 'new'), 'data-fid': 'new:open', onclick: () => setScope('new') }, '+ Generate new examples'),
      );
      paint(
        els.filters,
        Object.entries(FILTERS).map(([name, label]) =>
          h(
            'button',
            { type: 'button', class: 'chip stream-filter', 'aria-pressed': String(st.filter === name), 'data-fid': `filter:${name}`, onclick: () => setFilter(name) },
            label,
            ' ',
            h('strong', null, counts[name]),
          ),
        ),
      );
      const list = shown(rows, st.filter, st.open);
      const unsaved = new Set([...st.editors.values()].filter((editor) => editor.error || (moved(editor) && dirty(editor))).map((editor) => editor.family));
      const item = (row) =>
        h(
          'li',
          null,
          h(
            'button',
            { type: 'button', class: 'stream-row', 'aria-current': row.family === st.open ? 'true' : null, 'data-fid': `row:${row.family}`, onclick: () => open(row.family) },
            h('span', { class: 'stream-row-title' }, row.example.title),
            h(
              'span',
              { class: 'stream-row-marks' },
              h('span', { class: `stream-state stream-state-${row.state}` }, stateWords(row)),
              row.working.length ? h('span', { class: 'stream-mark stream-mark-working' }, 'Working') : null,
              row.changed && !st.seen.has(row.id) ? h('span', { class: 'stream-mark stream-mark-changed' }, 'Changed') : null,
              unsaved.has(row.family) ? h('span', { class: 'stream-mark stream-mark-unsaved' }, 'Not saved') : null,
            ),
          ),
        );
      paint(els.rows, list.length ? h('ol', { class: 'stream-rows-list' }, list.map(item)) : h('p', { class: 'muted' }, !st.view ? 'Opening the set…' : st.filter === 'all' ? noneYet(canWrite()) : NONE_SHOWN[st.filter]));
    }

    const marked = (parts) => parts.map((part) => (part.op === 'same' ? part.text : h(part.op, null, part.text)));

    // The text of one field as the expert reads it. `before` is the text it replaced while the changes are shown.
    function fieldText(example, field, before) {
      if (field === 'points') {
        const lines = before ? pointsDiff(before.points, example.points) : example.points.map((point) => [{ op: 'same', text: point }]);
        return lines.length ? h('ul', { class: 'points' }, lines.map((line) => h('li', null, marked(line)))) : h('span', { class: 'muted' }, 'No grading points yet.');
      }
      return marked(before ? wordDiff(before[field], example[field]) : [{ op: 'same', text: example[field] }]);
    }

    function drawField(row, field, before) {
      const slot = fields[field];
      const { body, foot } = slot;
      const editor = st.editors.get(editorKey(row.family, field));
      if (editor) {
        // The editor is one element for as long as it is open. It is put in place once and never drawn again.
        if (body.firstChild !== editor.el) {
          fill(body, editor.el);
          sigs.delete(body);
        }
        editor.el.readOnly = editor.saving;
        // The example moved on under the editor: what it holds now is shown, and only the button here puts the
        // typed text in its place. The sentence of a refusal is about the text that went, so it is not shown.
        const under = moved(editor);
        paint(foot, [
          under
            ? h(
                'div',
                { class: 'stream-moved', role: 'alert' },
                // The buttons stand on the line of the sentence. Under the new text they can be below the edge
                // of the pane, where a click away from the editor leaves them unseen.
                h(
                  'div',
                  { class: 'stream-moved-top' },
                  h('p', { class: 'stream-moved-say' }, MOVED),
                  h(
                    'p',
                    { class: 'stream-moved-acts' },
                    h('button', { type: 'button', class: 'btn btn-small', disabled: editor.saving, 'data-fid': `editor:over:${field}`, onclick: () => over(shownEditor(field)) }, 'Save my text'),
                    h('button', { type: 'button', class: 'btn btn-small btn-quiet', disabled: editor.saving, 'data-fid': `editor:drop:${field}`, onclick: () => close(shownEditor(field)) }, 'Drop my text'),
                  ),
                ),
                h('p', { class: 'label' }, NOW[field]),
                h('div', { class: 'stream-moved-text' }, fieldText(row.example, field, null)),
                h('p', { class: 'muted' }, 'Save my text puts what you typed in its place. Esc drops what you typed.'),
              )
            : editor.error
              ? h('p', { class: 'error', role: 'alert' }, editor.error)
              : null,
          editor.saving || !under
            ? h('p', { class: 'muted stream-keys' }, editor.saving ? 'Saving…' : `It saves when you click away. ${field === 'title' ? 'Enter' : 'Cmd or Ctrl with Enter'} saves now. Esc puts the old text back.`)
            : null,
        ]);
        // The note is brought into view when it comes on screen: the example changed under the editor, or
        // the expert opened an example whose editor has a note. A later draw of the same note leaves the pane
        // where the expert put it.
        if (under && slot.noted !== editor) newNote = foot;
        slot.noted = under ? editor : null;
        return;
      }
      const start = (event) => edit(field, event);
      paint(
        body,
        h(
          'div',
          {
            class: 'stream-text',
            role: 'button',
            tabindex: '0',
            'aria-roledescription': 'text you can edit',
            'data-fid': `edit:${field}`,
            onclick: start,
            onkeydown: (event) => {
              if (event.key !== 'Enter' && event.key !== ' ') return;
              event.preventDefault();
              edit(field);
            },
          },
          fieldText(row.example, field, before),
          h('span', { class: 'stream-hint', 'aria-hidden': 'true' }, 'Click to edit'),
        ),
      );
      paint(foot, null);
      slot.noted = null;
    }

    function drawOpen(row) {
      detail.hidden = !row;
      els.none.hidden = Boolean(row) || !st.view;
      paint(els.none, row || !st.view ? null : h('div', { class: 'empty' }, h('h2', null, 'No example is open'), h('p', null, noneYet(canWrite()))));
      if (!row) return;
      paint(els.head, [
        h(
          'p',
          { class: 'stream-status' },
          h('span', { class: `badge badge-${TONE[row.state]}` }, stateWords(row)),
          row.working.length ? h('span', { class: 'stream-working', role: 'status' }, 'The model is working on this example.') : null,
        ),
        row.state === 'out' && row.why ? h('p', { class: 'muted' }, row.why) : null,
      ]);
      const { changed } = row;
      // A changed example reads as the text it is now. What went is marked in it only after the expert asks.
      const showing = Boolean(changed?.before) && st.diffs.has(row.id);
      const doing = changed ? st.doing.get(changed.by) : null;
      const tags = changed?.before ? StudioKit.tagChanges(changed.before.tags, row.example.tags) : [];
      // The keep was for the text that went. Once the expert has judged the new text, the sentence is no longer true.
      const again = Boolean(changed?.was_kept) && row.state === 'check';
      paint(
        els.changed,
        changed
          ? h(
              'div',
              { class: 'stream-changed-block' },
              h(
                'div',
                { class: 'stream-changed-top' },
                h('p', { class: 'stream-changed-say' }, changedWords(changed)),
                h(
                  'span',
                  { class: 'stream-changed-foot' },
                  changed.before
                    ? h('button', { type: 'button', class: 'btn btn-small', 'data-fid': 'changed:diff', onclick: toggleChanges }, showing ? 'Hide changes' : 'Show changes')
                    : null,
                  changed.undo
                    ? h('button', { type: 'button', class: 'btn btn-small', disabled: Boolean(doing?.busy), 'data-fid': 'changed:undo', onclick: () => undo(current()?.changed?.by) }, doing?.busy ? 'Undoing…' : 'Undo')
                    : null,
                ),
              ),
              again ? h('p', { class: 'stream-changed-kept' }, KEPT_BEFORE) : null,
              showing ? h('p', { class: 'muted' }, 'The text that went is struck out. The new text is marked.') : null,
              showing && tags.length
                ? h('p', { class: 'muted' }, 'Tags: ', tags.map((tag) => `${tag.name.replace(/_/g, ' ')} was ${tag.was ?? 'not set'} and is now ${tag.now ?? 'not set'}`).join(', '), '.')
                : null,
              doing?.error ? h('p', { class: 'error', role: 'alert' }, doing.error) : null,
            )
          : null,
      );
      for (const field of Object.keys(FIELDS)) drawField(row, field, showing ? changed.before : null);
      const { card } = st;
      if (card.id !== row.id || !card.data) {
        paint(els.under, null);
        const drawn = paint(
          els.judge,
          card.status === 'error'
            ? h('div', { class: 'error', role: 'alert' }, h('p', null, card.error), h('button', { type: 'button', class: 'btn', 'data-fid': 'card:retry', onclick: loadCard }, 'Try again'))
            : null,
        );
        if (drawn) fitJudge();
        return;
      }
      // The buttons that judge hold on to the card they were drawn from, so a card read again is always drawn again.
      const { under, bar } = deps.judge(card.data, { id: 'review', focus: null, stale: card.status === 'error', loading: card.status === 'loading', reload: loadCard });
      paint(els.under, under, card.stamp);
      if (paint(els.judge, bar, card.stamp)) fitJudge();
    }

    // The tag boxes share the row of the two buttons when they fit. When they would wrap under the buttons,
    // one button stands in for them and opens them as a line, so the bar stays one row and the text keeps
    // its height. The bar is measured with the boxes in it, so the answer is the browser's own. It is measured
    // when the bar was drawn again or the window changed, and never while the expert picks a value.
    function fitJudge() {
      const tags = els.judge.querySelector('.fields');
      const first = tags?.parentNode.querySelector('button');
      els.judge.className = 'stream-judge';
      const tight = Boolean(first) && tags.offsetTop > first.offsetTop + first.offsetHeight / 2;
      if (!tight) {
        st.tags = false;
        tagsButton.remove();
        return;
      }
      if (tagsButton.parentNode !== tags.parentNode) tags.parentNode.insertBefore(tagsButton, tags);
      showTags();
    }

    function showTags() {
      tagsButton.setAttribute('aria-expanded', String(st.tags));
      els.judge.className = `stream-judge stream-judge-tight${st.tags ? ' stream-judge-tags' : ''}`;
    }

    function toggleTags() {
      st.tags = !st.tags;
      showTags();
      if (st.tags) els.judge.querySelector('.fields')?.querySelector('select')?.focus();
    }

    // Parts of one sentence line, with a space between them.
    const spaced = (parts) => parts.filter(Boolean).flatMap((part, at) => (at ? [' ', part] : [part]));

    // The expert's words on a line. A request for new examples says how many, and may have no words.
    function wordsOf(one) {
      const words = one.text ? h('q', { class: 'stream-said-text', title: one.text }, one.text) : null;
      if (one.scope !== 'new') return [words];
      return [words, h('span', { class: 'stream-said-where' }, words ? `as ${newOnes(one.count)}` : newOnes(one.count))];
    }

    function whereOf(one, rows) {
      if (one.scope === 'new') return null;
      if (one.scope === 'all') return h('span', { class: 'stream-said-where' }, 'on the whole set');
      const row = one.family ? openRow(rows, one.family) : null;
      return row
        ? h('button', { type: 'button', class: 'linklike stream-said-where', 'data-fid': `said:open:${one.id}`, onclick: () => open(one.family) }, `on ${row.example.title}`)
        : h('span', { class: 'stream-said-where' }, 'on one example');
    }

    // One instruction: a line with the expert's words, the example it was about, what became of it and its
    // button. The model's own sentence and the notes of `saidNotes` go under it at the full width.
    function saidItem(one, rows) {
      const doing = st.doing.get(one.id);
      const busy = Boolean(doing?.busy);
      const live = one.state === 'queued' || one.state === 'running';
      const notes = saidNotes(one);
      // New examples go to the end of the list, where the expert may not look. The line opens the first of them.
      // A line that reads the same is not drawn again, so the button looks the example up when it is pressed.
      const first = (list) => list.find((row) => row.changed?.by === one.id && row.changed.how === 'added');
      const openFirst = () => {
        const row = first(rowsNow());
        if (row) open(row.family, { reveal: true });
      };
      return h(
        'li',
        { class: `stream-item stream-said stream-said-${one.state}` },
        h(
          'p',
          { class: 'stream-said-line' },
          wordsOf(one),
          whereOf(one, rows),
          h('strong', { class: 'stream-said-state' }, saidWords(one)),
          one.state === 'running' && one.of > 1 ? h('progress', { class: 'stream-bar', max: String(one.of), value: String(one.done), 'aria-hidden': 'true' }) : null,
          h(
            'span',
            { class: 'stream-said-acts' },
            live ? h('button', { type: 'button', class: 'btn btn-small', disabled: busy, 'data-fid': `said:stop:${one.id}`, onclick: () => stop(one.id) }, busy ? 'Stopping…' : 'Stop') : null,
            one.state === 'landed' && one.added && first(rows)
              ? h('button', { type: 'button', class: 'btn btn-small', 'data-fid': `said:first:${one.id}`, onclick: openFirst }, one.added === 1 ? 'Open it' : 'Open the first')
              : null,
            one.undo ? h('button', { type: 'button', class: 'btn btn-small', disabled: busy, 'data-fid': `said:undo:${one.id}`, onclick: () => undo(one.id) }, busy ? 'Undoing…' : 'Undo') : null,
            one.state === 'failed' || one.state === 'stopped'
              ? h('button', { type: 'button', class: 'btn btn-small', 'data-fid': `said:again:${one.id}`, onclick: () => putBack(one) }, 'Put it back in the box')
              : null,
          ),
        ),
        one.say || notes.length
          ? h('p', { class: 'stream-said-more' }, spaced([one.say ? h('span', { class: one.state === 'failed' ? 'stream-said-why' : 'stream-said-model' }, one.say) : null, ...notes]))
          : null,
        doing?.error ? h('p', { class: 'error', role: 'alert' }, doing.error) : null,
      );
    }

    // An instruction the server has not said it has. One the server refused waits for the expert. One that got
    // no answer goes out again on its own.
    function outboxItem(entry) {
      const { say, sending, down, refused } = entry;
      const stuck = Boolean(refused) || down;
      return h(
        'li',
        { class: `stream-item stream-said${stuck ? ' stream-said-failed' : ''}` },
        h(
          'p',
          { class: 'stream-said-line' },
          wordsOf(say),
          h('strong', { class: 'stream-said-state' }, refused ? 'Not sent.' : down ? 'Not sent yet.' : sending ? 'Sending…' : 'Waiting to be sent.'),
          stuck
            ? h(
                'span',
                { class: 'stream-said-acts' },
                refused ? h('button', { type: 'button', class: 'btn btn-small', disabled: !allRead(), 'data-fid': `outbox:again:${say.id}`, onclick: () => sendAgain(entry) }, 'Try again') : null,
                h('button', { type: 'button', class: 'btn btn-small btn-quiet', disabled: !allRead(), 'data-fid': `outbox:drop:${say.id}`, onclick: () => dropUnsent(entry) }, 'Dismiss'),
              )
            : null,
        ),
        stuck ? h('p', { class: 'stream-said-more stream-said-why' }, refused || 'The app does not answer. The page sends this when it answers again.') : null,
      );
    }

    function offerItem(offer, rows, connected) {
      const row = offer.target ? (rows.find((one) => one.id === offer.target) ?? null) : null;
      const doing = st.doing.get(offer.id);
      const busy = Boolean(doing?.busy) || st.outbox.some((one) => one.say.id === offer.id);
      return h(
        'li',
        { class: 'stream-item stream-offer' },
        h(
          'p',
          { class: 'stream-said-line' },
          h('q', { class: 'stream-said-text', title: offer.text }, offer.text),
          h('span', { class: 'stream-said-where' }, offer.scope === 'all' ? 'about the whole set' : row ? `on ${row.example.title}` : 'on one example'),
          h(
            'span',
            { class: 'stream-said-acts' },
            h('button', { type: 'button', class: 'btn btn-small', disabled: busy || !connected, 'data-fid': `offer:run:${offer.id}`, onclick: () => runOffers([offer.id]) }, 'Run'),
            h('button', { type: 'button', class: 'btn btn-small btn-quiet', disabled: busy, 'data-fid': `offer:drop:${offer.id}`, onclick: () => stop(offer.id) }, 'Dismiss'),
          ),
        ),
        doing?.error ? h('p', { class: 'error', role: 'alert' }, doing.error) : null,
      );
    }

    function prefItem(pref) {
      const doing = st.doing.get(`pref:${pref.id}`);
      return h(
        'li',
        { class: 'stream-item stream-pref' },
        h(
          'p',
          { class: 'stream-said-line' },
          h('span', { class: 'stream-pref-say' }, pref.say),
          h(
            'span',
            { class: 'stream-said-acts' },
            h('button', { type: 'button', class: 'btn btn-small btn-quiet', disabled: Boolean(doing?.busy), 'data-fid': `pref:forget:${pref.id}`, onclick: () => forget(pref.id) }, 'Remove'),
          ),
        ),
        doing?.error ? h('p', { class: 'error', role: 'alert' }, doing.error) : null,
      );
    }

    // A job of the earlier flow that still runs, for example one that another window started.
    function jobBlock(job) {
      if (job?.state !== 'running') return null;
      return h(
        'div',
        { class: 'job stream-job' },
        h('p', { class: 'job-title' }, StudioKit.JOB[job.kind]),
        job.steps.length ? StudioKit.stepsView(job) : h('p', null, job.say),
        h('button', { type: 'button', class: 'btn btn-small', 'data-fid': 'job:stop', onclick: deps.stopJob }, 'Stop'),
      );
    }

    function drawFoot() {
      const info = model();
      const connected = Boolean(info?.connected);
      const scope = scopeNow(current());
      const asked = countOf(howMany.value);
      paint(els.foot, [
        connected
          ? h(
              'div',
              { class: 'stream-suggest', role: 'group', 'aria-label': 'Suggestions' },
              // Every suggestion is about the examples of the set. A set with none gets none.
              (rowsNow().length ? SUGGEST[scope] : []).map((text, at) => h('button', { type: 'button', class: 'chip', 'data-fid': `suggest:${scope}:${at}`, onclick: () => suggest(text) }, text)),
            )
          : h('p', { class: 'stream-off' }, info ? `${info.why_not || 'No model is connected.'} You can still edit the text and judge each example.` : ''),
        h('span', { class: 'muted stream-keys' }, `Enter ${scope === 'new' ? 'generates' : 'sends'}. Shift with Enter starts a new line.`),
        scope === 'new'
          ? h('button', { type: 'button', class: 'btn btn-primary', disabled: !connected || !st.view || asked === null, 'data-fid': 'say:send', onclick: send }, asked === null ? 'Generate' : `Generate ${count(asked, 'example', 'examples')}`)
          : h('button', { type: 'button', class: 'btn btn-primary', disabled: !connected || !st.view || !box.value.trim(), 'data-fid': 'say:send', onclick: send }, 'Send'),
      ]);
    }

    // The strip over the box shows what is new: every instruction that is not finished and the newest finished
    // one, newest first. The notes from before, the earlier instructions and what the model remembers are each
    // a count that opens its list over the strip, so they never take height from the example or the box.
    function drawDock(rows, row) {
      const { view } = st;
      const info = model();
      const connected = Boolean(info?.connected);
      const scope = scopeNow(row);
      const { now, last, earlier } = stripOf(view?.said ?? []);
      const lists = { notes: view?.offers ?? [], earlier, prefs: view?.prefs ?? [] };
      if (st.more && !lists[st.more].length) st.more = null;
      const counter = (name, label) =>
        lists[name].length
          ? h(
              'button',
              { type: 'button', class: 'chip stream-count', 'aria-expanded': String(st.more === name), 'aria-controls': 'stream-panel', 'data-fid': `more:${name}`, onclick: () => toggleMore(name) },
              label,
              ' ',
              h('strong', null, lists[name].length),
            )
          : null;
      const counters = [counter('notes', 'Notes to run'), counter('earlier', 'Earlier instructions'), counter('prefs', 'The model remembers')].filter(Boolean);
      const unsent = [...st.outbox].reverse();
      const moved = paint(els.activity, [
        jobBlock(deps.studio().view?.job),
        counters.length ? h('div', { class: 'stream-counts' }, counters) : null,
        unsent.length || now.length ? h('ol', { class: 'stream-lines', 'aria-label': 'Your instructions' }, unsent.map(outboxItem), now.map((one) => saidItem(one, rows))) : null,
      ]);
      // The newest instruction is the first line.
      if (moved) els.activity.scrollTop = 0;
      drawPanel(lists, rows, connected);
      const named = (one) => (one.scope !== 'new' ? `Your instruction “${one.text}”.` : one.text ? `Your request for ${newOnes(one.count)}, “${one.text}”.` : `Your request for ${newOnes(one.count)}.`);
      StudioKit.announce(els.heard, last ? spaced([named(last), saidWords(last), ...saidNotes(last)]).join('') : '');
      const chip = (name, label, disabled) =>
        h('button', { type: 'button', class: 'chip stream-scope-chip', 'aria-pressed': String(scope === name), disabled, 'data-fid': `scope:${name}`, onclick: () => setScope(name) }, label);
      const reach = scopeWords(scope, rows, row, countOf(howMany.value));
      paint(els.scope, [
        h('label', { class: 'stream-box-title', for: 'stream-say' }, scope === 'new' ? 'Ask the model for' : 'Tell the model what to change in'),
        h('span', { class: 'stream-scopes', role: 'group', 'aria-label': 'What the instruction changes' }, chip('one', 'This example', !row), chip('all', 'Whole set', false), chip('new', 'New examples', false)),
        h('p', { class: 'stream-scope-say', role: 'status', title: reach }, reach),
      ]);
      box.disabled = !connected;
      box.placeholder = !connected
        ? 'No model is connected.'
        : scope === 'new'
          ? 'What should the new examples cover? Leave this empty for more of what the set needs. Press Enter to generate.'
          : scope === 'one'
            ? 'For example: make this harder. Press Enter to send.'
            : 'For example: add 5 harder ones. Press Enter to send.';
      countRow.hidden = scope !== 'new';
      howMany.disabled = !connected;
      drawFoot();
    }

    function drawPanel(lists, rows, connected) {
      const name = st.more;
      els.panel.hidden = !name;
      if (!name) {
        paint(els.panel, null);
        return;
      }
      const item = { notes: (offer) => offerItem(offer, rows, connected), earlier: (one) => saidItem(one, rows), prefs: prefItem }[name];
      paint(els.panel, [
        h(
          'div',
          { class: 'stream-panel-head' },
          h('p', { class: 'stream-panel-say' }, MORE[name]),
          name === 'notes' && lists.notes.length > 1
            ? h('button', { type: 'button', class: 'btn btn-small', disabled: !connected, 'data-fid': 'offer:all', onclick: () => runOffers((st.view?.offers ?? []).map((offer) => offer.id)) }, 'Run all')
            : null,
          h('button', { type: 'button', class: 'btn btn-small btn-quiet', 'data-fid': 'more:close', onclick: () => toggleMore(name) }, 'Close'),
        ),
        h('ul', { class: 'stream-lines' }, lists[name].map(item)),
      ]);
    }

    // ---- what the expert does in the list and in the box

    function setFilter(name) {
      st.filter = name;
      keep();
      update();
    }

    // "New examples" lasts for one request. The scope from before it comes back after the request is sent, and
    // when the expert opens an example, so words meant for an example never go out as a request for new ones.
    function setScope(name) {
      if (name === 'new' && st.scope !== 'new') st.back = st.scope;
      st.scope = name;
      keep();
      update();
      if (!box.disabled) box.focus();
    }

    // A count opens its list and closes it. The Close button leaves the page with the list, so the focus goes
    // back to the count.
    function toggleMore(name) {
      st.more = st.more === name ? null : name;
      update();
      if (!st.more) deps.focusFid(`more:${name}`);
    }

    // What the box holds is kept as it is typed, and the box is as high as its text.
    function typedInBox() {
      keep();
      grow();
      drawFoot();
    }

    // A browser that sizes a text box by its text needs no help. In one that does not, the box would stay one
    // row high, so its height is set from its text here. The style sheet holds it to about six rows.
    const sized = globalThis.CSS?.supports?.('field-sizing', 'content') ?? true;
    function grow() {
      if (sized) return;
      box.style.height = 'auto';
      box.style.height = `${box.scrollHeight + box.offsetHeight - box.clientHeight}px`;
    }

    function toggleChanges() {
      const row = current();
      if (!row) return;
      if (!st.diffs.delete(row.id)) st.diffs.add(row.id);
      keep();
      update();
    }

    function open(family, { reveal = false } = {}) {
      if (!openRow(rowsNow(), family)) return;
      // Choosing an example gives up a request for new examples, even when the example is the open one.
      const asking = st.scope === 'new';
      if (asking) st.scope = st.back;
      if (family === st.open) {
        if (asking) {
          keep();
          update();
        }
        return;
      }
      st.open = family;
      st.heldFid = null;
      // The pane starts at its top. It is put there before the draw, so a note that the draw brings into view
      // stays there.
      read.scrollTop = 0;
      settle();
      update();
      if (reveal) byFid(`row:${family}`)?.scrollIntoView({ block: 'nearest' });
    }

    // A suggestion only fills the box. The expert reads it, changes it and sends it like any other text.
    function suggest(text) {
      if (box.disabled) return;
      const held = box.value.trim();
      const known = Object.values(SUGGEST).flat();
      box.value = !held || known.includes(held) ? text : `${box.value.trimEnd()} ${text}`;
      box.focus();
      box.setSelectionRange(box.value.length, box.value.length);
      typedInBox();
    }

    // An instruction goes back into the box as what it was: its words, what they were about, and for a request
    // for new examples its count. So words about one example never go out on the whole set, or as a request for
    // new examples. `family` is the example of an instruction about one example, when the server names it and
    // the list still holds it. Without it the words are about the example that is open.
    function restore(say, family) {
      if (say.scope === 'new') {
        howMany.value = String(say.count);
        if (st.scope !== 'new') st.back = st.scope;
      } else if (say.scope === 'one' && family) open(family);
      st.scope = say.scope;
      box.value = say.text;
      box.focus();
      box.setSelectionRange(box.value.length, box.value.length);
      typedInBox();
      update();
    }

    // "Put it back in the box", on an instruction that failed or was stopped. A box that holds other words is
    // left as it is, because two instructions in one box would go out as neither of them. Words that read like
    // a suggestion count too: the expert may have typed them.
    function putBack(one) {
      if (box.disabled) return;
      const held = box.value.trim();
      if (held && held !== one.text.trim()) {
        deps.toast('The box holds other words. Send them or empty the box, then put this back.');
        return;
      }
      restore(one, one.family);
    }

    function send() {
      // What the box is about is known once the examples are read. Before that, words about the open example
      // would go out on the whole set, so nothing goes out.
      if (!st.view) return;
      const text = box.value.trim();
      const row = current();
      const scope = scopeNow(row);
      const asked = countOf(howMany.value);
      if (!model()?.connected || (scope === 'new' ? asked === null : !text)) return;
      const say = scope === 'new' ? { id: deps.uuid(), text, scope, target: null, count: asked } : { id: deps.uuid(), text, scope, target: scope === 'one' ? row.id : null };
      if (scope === 'new') st.scope = st.back;
      // The instruction is stored before the box is emptied, so a page that closes between the two loses nothing.
      enqueue(say);
      box.value = '';
      typedInBox();
    }

    // ---- the outbox: what the expert sent and the server has not said it has, in the order it was typed
    //
    // An instruction is stored with the page's other choices as soon as it is sent, and it leaves only when
    // the server took it or lists it. It keeps its id each time it goes out, so the server never runs it twice.

    function enqueue(say) {
      if (st.outbox.some((one) => one.say.id === say.id)) return;
      st.outbox.push({ say, sending: false, down: false, refused: '' });
      keep();
      pump();
      update();
    }

    // One instruction goes out at a time, the oldest first, and the next one waits for its answer. So the
    // server gets them in the order they were typed. One that the server refused waits for the expert, and
    // the ones after it go on. When the expert asks for a refused one again, it waits its turn like the rest.
    function pump() {
      if (st.outbox.some((one) => one.sending)) return;
      const head = st.outbox.find((one) => !one.refused);
      if (head && !head.down) post(head);
    }

    async function post(entry) {
      entry.sending = true;
      update();
      const mine = ++st.sent;
      let answer = null;
      try {
        answer = await deps.call('POST', '/api/studio/say', entry.say);
      } catch {
        // No answer. The server may or may not have it, so it stays, and goes out again when the app answers.
      }
      entry.sending = false;
      const took = Boolean(answer) && answer.status >= 200 && answer.status < 300;
      // An answer that says the app took it, with a body that cannot be read, is no refusal: the app may have
      // it. It stays like one with no answer. The timer of `lost` asks again, and then the rows list it, or it
      // goes out again under its id.
      if (!answer || (took && !answer.data?.rows)) {
        entry.down = true;
        lost();
      } else if (!took) {
        entry.refused = sorry(answer.data, answer.status);
      } else {
        st.outbox = st.outbox.filter((one) => one !== entry);
        takeStream(answer.data, mine);
        wake();
      }
      keep();
      update();
      pump();
    }

    function sendAgain(entry) {
      entry.refused = '';
      keep();
      update();
      pump();
    }

    // A typed instruction goes back into the box when the box is empty: its words, with their scope and, for a
    // request for new examples, its count. The page stays on the example that is open, because an unsent
    // instruction knows its example only by an id that an edit changes. A note stays in its list.
    function dropUnsent(entry) {
      st.outbox = st.outbox.filter((one) => one !== entry);
      const { say } = entry;
      const note = (st.view?.offers ?? []).some((offer) => offer.id === say.id);
      if (!note && !box.value.trim() && !box.disabled) restore(say);
      typedInBox();
      update();
      pump();
    }

    // One click on a line of the dock. Its button is off while the call is on its way, and a refusal is shown
    // on that line in the server's words.
    async function act(id, work) {
      if (!id) return;
      st.doing.set(id, { busy: true, error: '' });
      update();
      const error = await work();
      if (error) st.doing.set(id, { busy: false, error });
      else st.doing.delete(id);
      update();
    }

    const stop = (id) => act(id, () => write(`/api/studio/said/${encodeURIComponent(id)}/stop`, {}));
    const forget = (id) => act(`pref:${id}`, () => write(`/api/studio/prefs/${encodeURIComponent(id)}/forget`, {}));
    const undo = (by) => act(by, async () => (await held(() => landing('/api/studio/undo', { id: by }))).say ?? '');

    // A note runs as the instruction the server offered, and takes its turn behind what was typed before it.
    function runOffers(ids) {
      for (const id of ids) {
        const offer = (st.view?.offers ?? []).find((one) => one.id === id);
        if (offer) enqueue(offer);
      }
      update();
    }

    // ---- editing in place

    function edit(field, event = null) {
      const row = current();
      if (!row || st.editors.has(editorKey(row.family, field))) return;
      // A click that ends a drag over the text selected it, to copy it.
      if (event && String(globalThis.getSelection?.() ?? '') !== '') return;
      const snap = snapOf(row);
      const base = textOf(snap, field);
      const editor = { key: editorKey(row.family, field), family: row.family, field, snap, error: '', saving: false, sent: null };
      editor.el = h('textarea', {
        class: `stream-editor stream-editor-${field}`,
        rows: field === 'title' ? '1' : '3',
        'aria-label': FIELDS[field],
        'data-fid': `editor:${field}`,
        // An editor that was closed leaves the page, and leaving can end with a blur of its own.
        onblur: () => st.editors.get(editor.key) === editor && !editor.saving && commit(editor),
        // The list marks an example whose text changed under words that are not saved.
        oninput: () => moved(editor) && update(),
        onkeydown: (keys) => {
          if (keys.key === 'Escape') {
            keys.preventDefault();
            if (!editor.saving) close(editor);
          } else if (keys.key === 'Enter' && (field === 'title' || keys.metaKey || keys.ctrlKey) && !keys.isComposing) {
            keys.preventDefault();
            if (!editor.saving) commit(editor, { asked: true });
          }
        },
      });
      editor.el.value = base;
      st.editors.set(editor.key, editor);
      update();
      editor.el.focus();
      editor.el.setSelectionRange(base.length, base.length);
    }

    function close(editor) {
      // The button that drops the text leaves the page with the editor, and would take the focus with it.
      const here = document.activeElement === editor.el || document.activeElement?.dataset.fid === `editor:drop:${editor.field}`;
      st.editors.delete(editor.key);
      update();
      if (here) deps.focusFid(`edit:${editor.field}`);
    }

    // The example is no longer the one the editor opened on: a model rewrote it, or it changed somewhere else.
    // The id of an example does not cover its title, so the whole text is compared, the field under the
    // editor too: what counts is what the example holds, and not what is typed.
    const moved = (editor) => {
      const row = openRow(rowsNow(), editor.family);
      return !row || !sameText(snapOf(row), editor.snap);
    };
    // The editor holds words that the example it opened on does not have.
    const dirty = (editor) => !sameText(typed(editor.field, editor.el.value), typed(editor.field, textOf(editor.snap, editor.field)));

    // A click away or the key that saves. `asked` is the key.
    function commit(editor, { asked = false } = {}) {
      const value = typed(editor.field, editor.el.value);
      if (!dirty(editor)) {
        close(editor);
        return;
      }
      // Nothing is saved over a text the expert has not been shown. The new text is under the editor, and
      // the button there saves. The key goes to that button, so a key pressed as the change came in saves nothing.
      if (moved(editor)) {
        update();
        if (asked) deps.focusFid(`editor:over:${editor.field}`);
        return;
      }
      queue(editor, value);
    }

    // The expert has the new text of the example in front of them, and puts what they typed in its place.
    function over(editor) {
      const row = openRow(rowsNow(), editor.family);
      if (!row || editor.saving) return;
      // The button leaves the page with the note. The focus goes to the typed words. From there it goes to the
      // saved text, as after the key that saves, and it stays on the words when the save is refused.
      editor.el.focus({ preventScroll: true });
      editor.snap = snapOf(row);
      if (dirty(editor)) queue(editor, typed(editor.field, editor.el.value));
      else close(editor);
    }

    function queue(editor, value) {
      Object.assign(editor, { saving: true, error: '' });
      // Edits go one after another, each on the text the one before it left. Two fields changed in a row
      // would else both name the example as it was before the first.
      const earlier = edits;
      edits = held(() => earlier.then(() => save(editor, value))).catch((error) => {
        console.error(error);
        Object.assign(editor, { saving: false, error: 'Something went wrong in the page. Your text is still here.' });
      });
      update();
    }

    async function save(editor, value) {
      // The example can move on while the edit waits for the one before it.
      if (moved(editor)) {
        editor.saving = false;
        return;
      }
      const { id, family, title, input, answer, points } = editor.snap;
      const body = { id, family, title, input, answer, points, [editor.field]: value };
      const text = JSON.stringify(body);
      // The same text sent again is the same edit. Text that changed since is a new one.
      if (editor.sent?.text !== text) editor.sent = { text, by: deps.uuid() };
      let here = false;
      // The saved rows show before the page has read the rest of the set, and the expert can leave another
      // field in that time. So the editors catch up before the rows show, and the page is drawn right after.
      const reply = await landing('/api/studio/edit', { by: editor.sent.by, ...body }, {
        before(stream) {
          // An editor of the same example that opened on the same text moves on with this save: the text that
          // went in is the text the expert saw, with what they typed. Any other change leaves it behind, and
          // it then says that the example changed.
          const row = openRow(stream.rows, family);
          const sent = row && sameText([row.example.title, row.example.input, row.example.answer, row.example.points], [body.title, body.input, body.answer, body.points]);
          for (const other of st.editors.values()) if (sent && other !== editor && sameText(other.snap, editor.snap)) other.snap = snapOf(row);
          here = document.activeElement === editor.el;
          st.editors.delete(editor.key);
        },
        after() {
          update();
          if (here) deps.focusFid(`edit:${editor.field}`);
        },
      });
      editor.saving = false;
      if (!reply.say) return;
      editor.error = reply.say;
      if (st.open !== editor.family) deps.toast(`Your edit was not saved. ${reply.say} Open the example to see your text.`);
      // The server says that the example is not the one this page shows, so what the page holds of the set
      // is old. The page asks what is current, and the rows follow when their tag moved. The new text then
      // shows under the editor. The editor does not wait for it.
      if (reply.status === 409) deps.readStudio();
    }

    // ---- reading and writing

    // Every answer that carries the rows comes through here, a read and a write alike, each with the number it
    // was sent under. An answer that is older than the rows on screen is not shown.
    function takeStream(view, mine) {
      if (mine < st.taken) return;
      st.taken = mine;
      st.view = view;
      // An instruction the server lists has arrived, whatever became of the answer to it.
      const listed = new Set(view.said.map((one) => one.id));
      st.outbox = st.outbox.filter((one) => !listed.has(one.say.id));
      settle();
      pump();
    }

    // After the rows or the open example changed: the open example still exists, its change counts as seen,
    // and its card is the one of the row on screen.
    function settle() {
      if (!st.view) return;
      const rows = st.view.rows;
      if (!openRow(rows, st.open)) {
        const near = st.open === null ? null : rows[Math.min(st.at, rows.length - 1)];
        st.open = (near ?? rows.find((row) => row.state === 'check') ?? rows[0])?.family ?? null;
      }
      const row = openRow(rows, st.open);
      st.at = Math.max(0, rows.indexOf(row));
      if (row?.changed) st.seen.add(row.id);
      const live = new Set(rows.map((one) => one.id));
      st.seen = new Set([...st.seen].filter((id) => live.has(id)));
      st.diffs = new Set([...st.diffs].filter((id) => live.has(id)));
      for (const editor of [...st.editors.values()]) {
        if (openRow(rows, editor.family)) continue;
        st.editors.delete(editor.key);
        if (dirty(editor)) deps.toast('The example you were editing is no longer in the set, so your text was not saved.');
      }
      deps.present(live);
      if ((row?.id ?? null) !== st.card.id) loadCard();
      keep();
    }

    async function loadCard() {
      const { card } = st;
      const row = current();
      const ticket = ++card.ticket;
      if (!row) {
        Object.assign(card, { id: null, data: null, status: 'idle', error: '' });
        return;
      }
      if (card.id !== row.id) Object.assign(card, { id: row.id, data: null });
      card.status = 'loading';
      try {
        const data = await deps.card(`case:${row.id}`);
        if (ticket !== card.ticket) return;
        Object.assign(card, { data, status: 'ready', error: '', stamp: card.stamp + 1 });
      } catch (error) {
        if (ticket !== card.ticket) return;
        Object.assign(card, { status: 'error', error: error.message });
      }
      update();
    }

    // The rows are read. It gives whether they came.
    async function fetchStream() {
      const mine = ++st.sent;
      let answer = null;
      try {
        answer = await deps.call('GET', '/api/studio/stream');
      } catch {
        // No answer.
      }
      if (answer?.status !== 200 || !answer.data?.rows) {
        // The tag is asked for again when the timer of `lost` runs.
        st.asked = '';
        lost(answer ? sorry(answer.data, answer.status) : '');
        return false;
      }
      takeStream(answer.data, mine);
      return true;
    }

    // One read of the stream at a time.
    function readStream() {
      st.reading ??= fetchStream().then((came) => {
        st.reading = null;
        // A tag that moved during the read is read at once. After a read that failed the page waits: asking
        // again here would ask without a pause for as long as the server is down.
        if (came) sync();
        update();
      });
      return st.reading;
    }

    // The studio view names the tag of the stream as it is now. A tag that moved means the rows on screen are
    // old. One tag is asked for once, so a server whose two tags never agree is not asked in a loop.
    function sync() {
      const tag = st.studio?.stream;
      if (!tag || tag === st.view?.tag || tag === st.asked || st.reading) return;
      st.asked = tag;
      readStream();
    }

    // A read got no answer, or an answer that was no view. One timer asks again, after a pause that grows to a
    // few seconds, for as long as it takes. `said` is the server's sentence when it gave one.
    function lost(said = '') {
      st.fails += 1;
      st.said = said;
      plan();
      update();
    }

    // The server answers again. What waited for it goes on: an instruction that was not sent, a card that was
    // not read.
    function found() {
      st.fails = 0;
      st.said = '';
      for (const one of st.outbox) one.down = false;
      if (st.card.status === 'error') loadCard();
      pump();
    }

    // A call that answers with the stream view. It gives '' when it worked, else the sentence to show.
    async function write(path, body) {
      const mine = ++st.sent;
      let answer;
      try {
        answer = await deps.call('POST', path, body);
      } catch (error) {
        return error.message;
      }
      const { status, data } = answer;
      if ((status !== 200 && status !== 202) || !data?.rows) return sorry(data, status);
      takeStream(data, mine);
      wake();
      return '';
    }

    // An edit, a landing and an undo change the set inside one request. The answer is the Landing, or `{ say }`
    // with the sentence to show. After a change the page reads the engine's state again, as after any commit.
    // A set that nobody has judged yet can change with no receipt, so the rows that moved count as a change too.
    // `before` runs on the new rows before the page holds them, and `after` once it does, both before that read.
    async function landing(path, body, { before, after } = {}) {
      const mine = ++st.sent;
      const shown = st.view?.tag;
      let answer;
      try {
        answer = await deps.call('POST', path, body);
      } catch (error) {
        return { say: error.message };
      }
      const { status, data } = answer;
      if (status !== 200 || !data?.stream) return { say: sorry(data, status), status };
      before?.(data.stream);
      takeStream(data.stream, mine);
      after?.();
      if (data.receipt || data.stream.tag !== shown) await deps.landed(data.receipt);
      return data;
    }

    // While the set is about to move, the buttons that judge are off: a call built on the set as it was would
    // be refused as out of date.
    const held = (work) => deps.hold(work).finally(update);

    // The page lands what is ready, because a job never writes to the set. One landing at a time.
    async function land() {
      if (st.landing) return;
      st.landing = true;
      const answer = await held(() => landing('/api/studio/land', {}));
      st.landing = false;
      st.error = answer.say ? `A change could not be put into the set. ${answer.say}` : '';
      // With nothing landed the view that said "ready" was old, or the landing failed. The next timed read
      // decides, so the server is asked once a second at most.
      if (!answer.receipt) st.rested = true;
      update();
    }

    // The one timer of the page. It runs while the model works or a result waits to be landed, and after a
    // read that failed, so the page neither stops asking while something is owed nor asks without a pause.
    function plan() {
      clearTimeout(st.timer);
      const view = st.studio;
      const busy = Boolean(view) && (view.working > 0 || view.to_land > 0);
      const wait = st.fails ? Math.min(POLL_MS * 2 ** (st.fails - 1), RETRY_MS) : POLL_MS;
      st.timer = st.fails || busy ? setTimeout(tick, wait) : 0;
    }

    async function tick() {
      st.timer = 0;
      st.rested = false;
      const fails = st.fails;
      const came = await deps.readStudio();
      // After a failure the page is whole again only when a studio view that was asked for after it came, and
      // the rows that view names were read. Any other answer can be older than the failure: a view from before
      // an instruction was taken says that nothing works, and the page would stop asking.
      if (fails && came) {
        if (st.reading) await st.reading;
        if (st.fails === fails) found();
      }
      plan();
      update();
    }

    const wake = () => deps.readStudio();

    function retry() {
      st.error = '';
      clearTimeout(st.timer);
      tick();
    }

    // ---- what the workbench page calls

    // Every studio view comes through here, whichever read or write brought it.
    function take(view) {
      st.studio = view;
      if (view.to_land > 0 && !st.rested) land();
      sync();
      plan();
      update();
    }

    function show(main) {
      if (root.parentNode !== main) {
        fill(main, root);
        // A pane that left the page comes back at its top, so a note in it is brought into view again.
        for (const slot of Object.values(fields)) slot.noted = null;
      }
      update();
      grow();
    }

    // After a commit or a landing: the rows and the open card are read again.
    async function reload() {
      // A read that began before the change shows the set as it was.
      if (st.reading) await st.reading;
      await Promise.all([readStream(), loadCard()]);
    }

    // Cmd or Ctrl with K goes to the box. j and k move through the list when no text field has the focus.
    function key(event) {
      if ((event.metaKey || event.ctrlKey) && !event.altKey && !event.shiftKey && event.key.toLowerCase() === 'k') {
        event.preventDefault();
        if (!box.disabled) box.focus();
        return;
      }
      // Esc in the box or in the count gives up the request for new examples. What was typed stays. It comes
      // before the list over the strip, so the focus stays in the box and the next Esc closes the list.
      if (event.key === 'Escape' && st.scope === 'new' && (event.target === box || event.target === howMany)) {
        event.preventDefault();
        setScope(st.back);
        return;
      }
      // Esc closes the list that is open over the strip.
      if (event.key === 'Escape' && st.more) {
        event.preventDefault();
        toggleMore(st.more);
        return;
      }
      if (event.metaKey || event.ctrlKey || event.altKey || (event.key !== 'j' && event.key !== 'k')) return;
      if (event.target?.closest?.('input, textarea, select, [contenteditable]')) return;
      const rows = rowsNow();
      const next = neighbour(rows, shown(rows, st.filter, st.open), st.open, event.key === 'j' ? 1 : -1);
      if (next) open(next.family, { reveal: true });
      event.preventDefault();
    }

    // A window that changed its width can give the tag boxes their room back, or take it.
    globalThis.addEventListener?.('resize', fitJudge);

    return { el: root, show, take, reload, key, lost };
  }

  return { mount, wordDiff, pointsDiff, scopeWords, countOf, stateWords, filterCounts, shown, openRow, neighbour, saidWords, saidNotes, stripOf, changedWords };
})();
