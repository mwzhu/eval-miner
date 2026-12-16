'use strict';

// What the home page and the workbench page share. The file gives the page one name and nothing else.
const StudioKit = (() => {
  const POLL_MS = 2000;

  // ---- lookups
  //
  // The server names tags, columns and checks with the expert's own words, and "constructor" is a fine name for
  // a column. So nothing here is looked up on an object that inherits from Object.prototype:
  //   table   a fixed set of the page's own words, keyed by a value the server sends.
  //   dict    a map the page builds, keyed by names the server sends.
  //   parse   what the server sends. Every object in it comes without a prototype.
  //   own     one value of an object that may have a prototype.
  const dict = (entries) => Object.assign(Object.create(null), entries);
  const table = (entries) => Object.freeze(dict(entries));
  const own = (object, key) => (object !== null && object !== undefined && Object.hasOwn(object, key) ? object[key] : undefined);
  const parse = (text) => JSON.parse(text, (_, value) => (value !== null && typeof value === 'object' && !Array.isArray(value) ? dict(value) : value));

  // The same limits the server holds, so a file that cannot be taken is not read at all.
  const LIMIT = table({ set: 5_000_000, material: 1_000_000 });
  const SHOWN_COLUMNS = 40;
  const ACCEPT = table({ set: ['.csv', '.json', '.jsonl'], material: ['.txt', '.md', '.csv', '.json'] });
  const ROLE = table({
    input: 'What is asked',
    answer: 'The answer',
    points: 'Grading points',
    title: 'A title',
    tag: 'A tag',
    ignore: 'Not used',
  });
  // A set has one of each of these. A second column with the same use takes it from the first.
  const SOLE = table({ input: 'what is asked', answer: 'the answer', points: 'the grading points', title: 'the title' });
  const JOB = table({
    plan: 'Drafting a plan',
    generate: 'Writing examples',
    revise: 'Writing the next version',
    import: 'Reading your set',
  });

  // ---- dom

  function kids(children) {
    return children
      .flat(Infinity)
      .filter((child) => child !== null && child !== undefined && child !== false && child !== '')
      .map((child) => (child instanceof Node ? child : String(child)));
  }

  function h(tag, attrs, ...children) {
    const el = document.createElement(tag);
    for (const [name, value] of Object.entries(attrs ?? {})) {
      if (value === null || value === undefined || value === false) continue;
      if (name.startsWith('on')) el.addEventListener(name.slice(2), value);
      else if (name === 'class') el.className = value;
      else if (name === 'value') el.value = value;
      else el.setAttribute(name, value === true ? '' : value);
    }
    el.append(...kids(children));
    return el;
  }

  function fill(el, ...children) {
    el.replaceChildren(...kids(children));
  }

  const count = (n, one, many) => `${n} ${n === 1 ? one : many}`;
  const glyph = (mark) => h('span', { class: 'glyph', 'aria-hidden': 'true' }, mark);

  function uuid() {
    if (crypto.randomUUID) return crypto.randomUUID();
    return Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, '0')).join('');
  }

  // A redraw replaces every element. The control that had focus is found again by its data-fid.
  function keepFocus(work) {
    const active = document.activeElement;
    const fid = active?.dataset?.fid;
    const caret = fid && active.matches('textarea, input[type="text"]') ? [active.selectionStart, active.selectionEnd] : null;
    work();
    if (!fid || document.activeElement?.dataset?.fid === fid) return;
    const next = focusFid(fid);
    if (next && caret) next.setSelectionRange(...caret);
  }

  function focusFid(fid) {
    const target = [...document.querySelectorAll('[data-fid]')].find((el) => el.dataset.fid === fid);
    target?.focus({ preventScroll: true });
    return target ?? null;
  }

  // A live region speaks when its text changes. Setting the same words again must stay silent.
  function announce(region, text) {
    if (region && region.textContent !== text) region.textContent = text;
  }

  // ---- routes

  // Its message is what the server said, as written.
  class Sorry extends Error {}

  async function request(method, path, body) {
    const init = { method, cache: 'no-store', headers: { Accept: 'application/json' } };
    if (body !== undefined) {
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(body);
    }
    let response;
    try {
      response = await fetch(path, init);
    } catch {
      throw new Sorry('The app did not answer. Check that it is still running, then try again.');
    }
    const data = await response
      .text()
      .then(parse)
      .catch(() => null);
    if (response.ok && data !== null) return data;
    throw new Sorry(data && typeof data.say === 'string' ? data.say : `The app could not do that (error ${response.status}).`);
  }

  // The person went somewhere else while this was on its way. Nothing is to be done with it.
  class Gone extends Error {}

  // One stay on one eval set, or on the page that makes a new one. Everything an action waits for goes through
  // the visit it started in, so an action can only ever touch the place it began:
  //   - after `leave()` nothing more is sent, and whatever was on its way ends in `Gone`. The read of `reread()`,
  //     which `forget` also ends with, is the exception: it never throws, so it ends quietly.
  //   - every view the page may show is handed to `onView`, newest last. A read that was sent before the page
  //     took a newer answer is dropped: it resolves to null. A write always gets its own answer back, and when
  //     a newer answer was taken first, that answer stays on the page and the view is read again. The view is
  //     also read again after a read that was dropped for a write sent before it.
  //   - while the newest view has a running job, the view is read again every two seconds. A page whose
  //     `onError` gives true asks again itself after a read that failed.
  // `base` is "/p/<id>", or null until `create` makes the eval set.
  function visit(base, { onView = () => {}, onError = () => {} } = {}) {
    let at = base === null ? null : `${base}/api/studio`;
    let alive = true;
    let timer = 0;
    let sent = 0;
    let floor = 0; // an answer numbered at or below this is older than what the page shows
    let shown = 0; // the number of the request whose answer the page shows

    // One order for reads and writes: an answer is shown only when nothing newer was taken before it came.
    const overtaken = (mine) => mine <= floor;

    async function here(start) {
      if (!alive) throw new Gone();
      try {
        const value = await start();
        if (alive) return value;
      } catch (error) {
        if (alive) throw error;
      }
      throw new Gone();
    }

    function take(view) {
      clearTimeout(timer);
      timer = view.job?.state === 'running' ? setTimeout(poll, POLL_MS) : 0;
      onView(view);
    }

    async function read() {
      const mine = ++sent;
      const view = await here(() => request('GET', at));
      if (overtaken(mine)) {
        // The page shows the answer to a write that was sent before this read, so this read can be the newer
        // of the two. A fresh read is newer than both. One read asks, however many reads the write overtook.
        if (mine > shown) {
          shown = floor;
          clearTimeout(timer);
          poll();
        }
        return null;
      }
      floor = shown = mine;
      take(view);
      return view;
    }

    async function write(path, body) {
      const mine = ++sent;
      const view = await here(() => request('POST', `${at}${path}`, body));
      if (overtaken(mine)) {
        // The answer that came first may still be from before this write, so neither is known to be the
        // newest. A fresh read is.
        clearTimeout(timer);
        poll();
      } else {
        // A read on its way may have been answered before the write was done.
        floor = sent;
        shown = mine;
        take(view);
      }
      return view;
    }

    async function poll() {
      timer = 0;
      try {
        await read();
      } catch (error) {
        if (error instanceof Gone) return;
        if (onError(error.message) !== true) timer = setTimeout(poll, POLL_MS);
      }
    }

    // The view is read again now, in place of the read that was planned. It never throws: a read that failed
    // is told to `onError`, so the page that asks again itself goes on asking.
    function reread() {
      clearTimeout(timer);
      return poll();
    }

    return {
      view: read,
      reread,
      upload: (upload) => write('/files', upload),
      remove: (fileId) => write(`/files/${encodeURIComponent(fileId)}/remove`, {}),
      plan: (plan) => write('/plan', plan),
      start: (job) => write('/jobs', job),
      cancel: (id) => write(`/jobs/${encodeURIComponent(id)}/cancel`, {}),
      offer: (offer) => write('/proposal', offer),
      // The model forgets a line it remembered. The route answers with the stream, which this visit does not
      // hold, so the view is read again after it. The line is forgotten once the route has answered. A read
      // that fails after that is asked again like any other read, and is no failure of the removal.
      async forget(id) {
        await here(() => request('POST', `${at}/prefs/${encodeURIComponent(id)}/forget`, {}));
        await reread();
      },
      home: () => here(() => request('GET', '/api/home')),
      // The new eval set becomes the place of this visit.
      async create(project) {
        const card = await here(() => request('POST', '/api/projects', project));
        at = `/p/${encodeURIComponent(card.id)}/api/studio`;
        return card;
      },
      // Anything else an action waits for, such as reading a file from the disk.
      wait: (promise) => here(() => promise),
      leave() {
        alive = false;
        clearTimeout(timer);
      },
    };
  }

  // ---- files

  function fileProblem(file, role) {
    const dot = file.name.lastIndexOf('.');
    const ext = dot === -1 ? '' : file.name.slice(dot).toLowerCase();
    if (ext === '.pdf') return `${file.name} is a PDF. A PDF cannot be read yet. Copy the text out of it and paste it here.`;
    if (!ACCEPT[role].includes(ext)) {
      const kinds = ACCEPT[role].join(', ');
      return `${file.name} cannot be read. Use a file that ends in ${kinds}${role === 'material' ? ', or paste the text' : ''}.`;
    }
    if (file.size > LIMIT[role]) {
      return role === 'set'
        ? `${file.name} is over 5 MB. Split it into smaller files.`
        : `${file.name} is over 1 MB. The material of one eval set can hold 1 MB of text in total. Send a shorter file.`;
    }
    return '';
  }

  function readFile(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result));
      reader.onerror = () => reject(new Sorry(`${file.name} could not be read.`));
      reader.readAsText(file);
    });
  }

  // The server tells the three set formats apart by the name, so pasted text gets a name that fits it.
  function pastedSetName(text) {
    const first = text.trimStart()[0];
    return first === '[' ? 'pasted.json' : first === '{' ? 'pasted.jsonl' : 'pasted.csv';
  }

  // The file input stays in the tab order. The label around it looks like a button.
  function filePicker(label, role, { multiple = false, disabled = false, fid = null, onFiles }) {
    const input = h('input', {
      type: 'file',
      class: 'sr-only',
      accept: ACCEPT[role].join(','),
      'aria-label': label,
      multiple,
      disabled,
      'data-fid': fid,
    });
    input.addEventListener('change', () => {
      const files = [...input.files];
      input.value = '';
      if (files.length) onFiles(files);
    });
    return h('label', { class: `btn pick${disabled ? ' pick-off' : ''}` }, label, input);
  }

  // The uses of every column once `name` is used as `role`. A set has one question, one answer, one list of
  // grading points and one title, so a column that held that use before gives it up. `displaced` names those.
  function remapped(columns, name, role) {
    const displaced = [];
    const mapping = dict();
    for (const column of columns) {
      if (column.name === name) mapping[column.name] = role;
      else if (role in SOLE && column.role === role) {
        mapping[column.name] = 'ignore';
        displaced.push(column.name);
      } else mapping[column.name] = column.role;
    }
    return { mapping, displaced };
  }

  // One sentence for each use that more than one column holds. The server reads the last of them.
  function roleClashes(columns) {
    const held = dict();
    for (const column of columns) if (column.role in SOLE) (held[column.role] ??= []).push(column.name);
    return Object.entries(held)
      .filter(([, names]) => names.length > 1)
      .map(([role, names]) => `${names.length} columns are used as ${SOLE[role]}: ${names.join(', ')}. Only ${names.at(-1)} is read. Set the others to “${ROLE.ignore}” or to a tag.`);
  }

  // A set file as the expert knows it: one line for each column, with what it is used as and its first values.
  // The values of one column are not lined up with those of the next: each column skips its own empty cells.
  // `onRole(name, role)` is null when the page no longer holds the file's text.
  function columnsTable(file, onRole) {
    const named = file.columns.filter((column) => column.role in SOLE);
    const others = file.columns.filter((column) => !(column.role in SOLE));
    const shown = [...named, ...others].slice(0, SHOWN_COLUMNS);
    const hidden = file.columns.length - shown.length;
    const role = (column) => {
      const select = h(
        'select',
        {
          'aria-label': `Use the column ${column.name} as`,
          disabled: !onRole,
          'data-fid': `role:${file.id}:${column.name}`,
          onchange: (event) => onRole(column.name, event.target.value),
        },
        Object.entries(ROLE).map(([value, label]) => h('option', { value }, label)),
      );
      select.value = column.role;
      return select;
    };
    return h(
      'div',
      { class: 'sheet-wrap', tabindex: '0', role: 'group', 'aria-label': `The columns of ${file.name}` },
      h(
        'table',
        { class: 'sheet' },
        h('thead', null, h('tr', null, h('th', { scope: 'col' }, 'Column'), h('th', { scope: 'col' }, 'Used as'), h('th', { scope: 'col' }, 'Its first values'))),
        h(
          'tbody',
          null,
          shown.map((column) =>
            h(
              'tr',
              null,
              h('th', { scope: 'row' }, column.name),
              h('td', { class: 'sheet-role' }, role(column)),
              h('td', null, column.sample.length ? column.sample.map((value) => h('span', { class: 'sheet-cell' }, value)) : h('span', { class: 'muted' }, 'Empty')),
            ),
          ),
        ),
      ),
      hidden > 0 ? h('p', { class: 'muted sheet-more' }, `${count(hidden, 'more column is', 'more columns are')} not shown. To change one of them, keep fewer columns in the file.`) : null,
    );
  }

  // ---- tags

  // How many of `rows` carry each value of each tag in `names`. A correction the expert saved counts in place
  // of the value the example was written with. A row with no value for a tag counts as "unset".
  function tagTotals(rows, names) {
    const totals = dict();
    for (const name of names) {
      totals[name] = dict();
      for (const row of rows) {
        const value = own(row.outcome.edits, name) ?? own(row.facets, name) ?? 'unset';
        totals[name][value] = (totals[name][value] ?? 0) + 1;
      }
    }
    return totals;
  }

  // The tags of a rewritten example that differ from the ones it had: [{ name, was, now }]. A tag only one side
  // has reads as null on the other.
  function tagChanges(before, after) {
    const names = [...new Set([...Object.keys(before), ...Object.keys(after)])];
    return names
      .map((name) => ({ name, was: own(before, name) ?? null, now: own(after, name) ?? null }))
      .filter((change) => change.was !== change.now);
  }

  // A reason on a card names a tag and the value the example was written with. This is the value the tag has
  // now when the expert corrected it (saved in `fields`, or picked and not yet saved in `edits`), else null.
  function correctedTo(chip, fields, edits) {
    if (chip.term.values.length !== 1) return null;
    const now = own(edits, chip.term.facet) ?? own(fields, chip.term.facet);
    return now === undefined || now === '' || now === chip.term.values[0] ? null : now;
  }

  // ---- model and jobs

  function modelChip(model) {
    if (model.connected) {
      return h('span', { class: 'model model-on' }, h('span', { class: 'model-dot', 'aria-hidden': 'true' }), `Model: ${model.label || 'connected'}`);
    }
    return h('span', { class: 'model model-off' }, 'No model connected');
  }

  // The chip, and when no model is connected the server's words on how to get one.
  function modelLine(model) {
    return h('p', { class: 'model-line' }, modelChip(model), model.connected ? null : h('span', { class: 'muted' }, model.why_not));
  }

  // Steps can overlap, so more than one can be under way.
  //   done    every part of it is finished.
  //   now     the job runs and this step is the first unfinished one, or has begun.
  //   failed  the job stopped and this is the first unfinished step.
  //   later   not begun.
  function stepState(job, step, index, first) {
    if (step.of > 0 && step.done >= step.of) return 'done';
    if (job.state === 'running') return index === first || step.done > 0 ? 'now' : 'later';
    if ((job.state === 'failed' || job.state === 'interrupted') && index === first) return 'failed';
    return 'later';
  }

  const STEP_MARK = table({ done: '✓', now: '●', failed: '!', later: '○' });
  const STEP_WORD = table({ done: 'done', now: 'under way', failed: 'stopped here', later: 'not started' });

  function stepsView(job) {
    const first = job.steps.findIndex((step) => step.done < step.of);
    return h(
      'ol',
      { class: 'steps' },
      job.steps.map((step, index) => {
        const state = stepState(job, step, index, first);
        const bar = state === 'now' && step.of > 1 ? h('progress', { class: 'step-bar', max: String(step.of), value: String(step.done), 'aria-hidden': 'true' }) : null;
        return h(
          'li',
          { class: `step step-${state}` },
          glyph(STEP_MARK[state]),
          h('span', { class: 'step-say' }, step.say),
          step.of > 1 && state !== 'later' ? h('span', { class: 'step-count' }, `${step.done} of ${step.of}`) : null,
          h('span', { class: 'sr-only' }, `, ${STEP_WORD[state]}`),
          bar,
        );
      }),
    );
  }

  // What a screen reader hears while a job runs: the step that is under way, not every count.
  function jobHeard(job) {
    if (job.state !== 'running') return job.state === 'failed' || job.state === 'interrupted' ? job.error || job.say : job.say;
    const first = job.steps.find((step) => step.done < step.of);
    return first ? `${first.say}…` : `${JOB[job.kind]}…`;
  }

  return {
    ACCEPT,
    Gone,
    JOB,
    ROLE,
    Sorry,
    announce,
    columnsTable,
    correctedTo,
    count,
    dict,
    fileProblem,
    filePicker,
    fill,
    focusFid,
    glyph,
    h,
    jobHeard,
    keepFocus,
    modelChip,
    modelLine,
    own,
    parse,
    pastedSetName,
    readFile,
    remapped,
    roleClashes,
    stepsView,
    table,
    tagChanges,
    tagTotals,
    uuid,
    visit,
  };
})();
