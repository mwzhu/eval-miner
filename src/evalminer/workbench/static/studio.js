'use strict';

const { h, fill, count, glyph, focusFid, table, Sorry, Gone } = StudioKit;

const SAMPLES = [
  'Questions about NBA rules and the salary cap, answered the way a league-office expert would.',
  'Customer emails about a late delivery, answered politely with a clear next step.',
  'Questions about a rental contract, answered in plain words with the clause that applies.',
];
const QUICK_COUNTS = [20, 40, 80];
const DEFAULT_COUNT = 40;
const MAX_COUNT = 400;
const MAX_TAGS = 3;
const MIN_VALUES = 2;
const MAX_VALUES = 8;

// Setting up an eval set is three steps on one screen. Exactly one is open:
//   describe  the sentence, an eval set, material. A plan job runs here.
//   plan      the plan as a form. Nothing is written before the expert has seen it.
//   write     a generate or import job: progress, then "Open the set".
// The step is the page's own state. After a reload it is worked out from the project (stageOf).
const STAGES = ['describe', 'plan', 'write'];
const STAGE_TITLE = table({ describe: 'Say what to evaluate', plan: 'Check the plan', write: 'Write the set' });
const STOPPED = ['failed', 'interrupted'];
const JOB_PILL = table({
  running: ['wait', 'The model is working'],
  ready: ['in', 'A result is waiting for you'],
  failed: ['out', 'The last run stopped on an error'],
  interrupted: ['out', 'The last run was interrupted'],
});

const els = Object.fromEntries(['top', 'main', 'status'].map((id) => [id, document.getElementById(id)]));

// Everything below belongs to one visit: one stay on the home page, on a new eval set, or on one eval set
// that is being set up. Going somewhere else starts a new visit with all of it fresh. An action waits only
// through the visit it started in (StudioKit.visit), so it cannot write to another eval set or onto this
// state once the person has left.
//
// visit     what every call of this stay goes through.
// route     the part of the address that names this stay: "", "new" or "p=<id>".
// created   the eval set exists on the server. Its sentence is fixed from then on.
// view      the project's studio view, as the server last sent it. null until the project exists.
// texts     the text of each set file added on this visit, by name. Changing a column's use sends it again.
// busy      the one action that is on its way: { area, say }.
// said      per area of the screen, the words about the last thing that went wrong there.
// told      per area, plain words about what the last action did that the person did not ask for.
// awaiting  the id of the plan job whose plan goes into the form when it is ready.
//
// What the person types is theirs: the sentence, the paste boxes (null when closed) and the plan form.
// An answer from the server never writes over them. The one exception is the plan the person asked the
// model to draft. While an action that sends one of them is on its way, it cannot be typed in, so what
// the page shows is what was sent.
const fresh = () => ({
  visit: null,
  route: '',
  created: false,
  view: null,
  stage: 'describe',
  sentence: '',
  form: null,
  drafted: false,
  checked: false,
  texts: new Map(),
  paste: { set: null, material: null },
  busy: null,
  said: {},
  told: {},
  awaiting: null,
  focus: null,
});

const state = { screen: 'loading', error: '', home: null, ...fresh() };

const percent = (share) => `${Math.floor(share * 100 + 1e-9)}%`;
const jobRunning = () => state.view?.job?.state === 'running';
const isOff = () => Boolean(state.busy) || jobRunning();
const filesOf = (role) => (state.view?.files ?? []).filter((file) => file.role === role);

// ---- actions

// A control that is off while the work runs cannot hold the focus, so the focus goes back to it
// after, or to the step's heading when the work replaced the control.
// `work` gets the visit the action started in and waits for nothing else. When the person leaves before
// it ends, the work stops at its next wait and nothing here is touched.
async function run(area, say, work) {
  if (state.busy) return;
  const { visit } = state;
  const fid = document.activeElement?.dataset?.fid;
  state.busy = { area, say };
  delete state.said[area];
  delete state.told[area];
  render();
  let failure = '';
  try {
    await work(visit);
  } catch (error) {
    if (error instanceof Gone) return;
    if (!(error instanceof Sorry)) console.error(error);
    failure = error instanceof Sorry ? error.message : 'Something went wrong in the page. Reload it and try again.';
  }
  if (visit !== state.visit) return;
  if (failure) state.said[area] = failure;
  state.busy = null;
  render();
  if (fid && document.activeElement === document.body) focusFid(fid) ?? focusFid(`stage:${state.stage}`);
}

function go(stage, focus = `stage:${stage}`) {
  state.stage = stage;
  state.focus = focus;
  render();
}

// Every view the visit takes comes through here, whichever call brought it.
function adopt(view) {
  if (view.project.stage === 'open') {
    state.visit.leave();
    location.assign(`/p/${encodeURIComponent(view.project.id)}/`);
    return;
  }
  const opened = state.screen !== 'onboard';
  state.view = view;
  delete state.said.poll;
  if (opened) {
    // An eval set opened by its address: the step and the form are worked out from what the server holds.
    const stage = stageOf(view);
    Object.assign(state, { screen: 'onboard', form: view.plan ? formOf(view.plan) : null, stage, focus: `stage:${stage}` });
  }
  const job = view.job;
  if (job?.kind === 'plan' && job.state === 'running') {
    // Also a job this page did not start, such as one that was running when the page was loaded again.
    state.awaiting = job.id;
  } else if (job && job.id === state.awaiting) {
    state.awaiting = null;
    if (view.plan && !STOPPED.includes(job.state) && job.state !== 'cancelled') {
      state.form = formOf(view.plan);
      state.drafted = true;
      state.checked = false;
      state.stage = 'plan';
      state.focus = 'stage:plan';
    }
  }
  render();
}

async function ensureProject(visit) {
  if (state.view) return true;
  if (!state.created) {
    const sentence = state.sentence.trim();
    if (!sentence) {
      state.said.sentence = 'Write this sentence first. It gives your eval set its name.';
      state.focus = 'sentence';
      return false;
    }
    const card = await visit.create({ sentence, name: '' });
    state.created = true;
    state.route = `p=${encodeURIComponent(card.id)}`;
    history.replaceState(null, '', `#${state.route}`);
  }
  await visit.view();
  return true;
}

async function sendSet(visit, name, text, mapping) {
  await visit.upload({ role: 'set', name, text, mapping });
  state.texts.set(name, text);
}

function addSetFiles(files) {
  run('set', files.length === 1 ? `Reading ${files[0].name}…` : `Reading ${files.length} files…`, async (visit) => {
    const problems = files.map((file) => StudioKit.fileProblem(file, 'set')).filter(Boolean);
    if (problems.length) throw new Sorry(problems.join(' '));
    if (!(await ensureProject(visit))) return;
    for (const file of files) await sendSet(visit, file.name, await visit.wait(StudioKit.readFile(file)), {});
  });
}

function remap(file, column, role) {
  const { mapping, displaced } = StudioKit.remapped(file.columns, column, role);
  run('set', 'Reading the columns again…', async (visit) => {
    await sendSet(visit, file.name, state.texts.get(file.name), mapping);
    if (displaced.length) {
      state.told.set = `A set has one column for ${StudioKit.ROLE[role].toLowerCase()}. ${displaced.join(', ')} had that use and is now set to “${StudioKit.ROLE.ignore}”.`;
    }
  });
}

function removeFile(file) {
  run(file.role, `Removing ${file.name}…`, async (visit) => {
    await visit.remove(file.id);
    state.texts.delete(file.name);
    state.focus = `${file.role}:pick`;
  });
}

function addMaterialFiles(files) {
  run('material', files.length === 1 ? `Reading ${files[0].name}…` : `Reading ${files.length} files…`, async (visit) => {
    if (!(await ensureProject(visit))) return;
    const problems = [];
    for (const file of files) {
      try {
        const problem = StudioKit.fileProblem(file, 'material');
        if (problem) throw new Sorry(problem);
        await visit.upload({ role: 'material', name: file.name, text: await visit.wait(StudioKit.readFile(file)), mapping: {} });
      } catch (error) {
        if (!(error instanceof Sorry)) throw error;
        problems.push(error.message);
      }
    }
    if (problems.length) throw new Sorry(problems.join(' '));
  });
}

function freeName(base, taken) {
  const dot = base.lastIndexOf('.');
  let name = base;
  for (let n = 2; taken.has(name); n += 1) name = `${base.slice(0, dot)}-${n}${base.slice(dot)}`;
  return name;
}

function addPasted(role) {
  const text = state.paste[role] ?? '';
  if (!text.trim()) {
    focusFid(`${role}:pastebox`);
    return;
  }
  run(role, 'Reading the text…', async (visit) => {
    if (!(await ensureProject(visit))) return;
    const taken = new Set(state.view.files.map((file) => file.name));
    const name = freeName(role === 'set' ? StudioKit.pastedSetName(text) : 'pasted.txt', taken);
    if (role === 'set') await sendSet(visit, name, text, {});
    else await visit.upload({ role, name, text, mapping: {} });
    state.paste[role] = null;
    state.focus = `${role}:paste`;
  });
}

function draftPlan() {
  run('describe', 'Asking the model for a plan…', async (visit) => {
    if (!(await ensureProject(visit))) return;
    const id = StudioKit.uuid();
    state.awaiting = id;
    await visit.start({ id, kind: 'plan', count: null });
  });
}

function ownPlan() {
  run('describe', 'Opening the plan…', async (visit) => {
    if (!(await ensureProject(visit))) return;
    state.form = formOf(state.view.plan, state.view.project.sentence);
    state.drafted = false;
    state.checked = false;
    state.stage = 'plan';
    state.focus = 'stage:plan';
  });
}

// The same id is the same job, so the server takes it up where it stopped.
function runAgain(area) {
  const { id, kind } = state.view.job;
  run(area, 'Starting again…', async (visit) => {
    if (kind === 'plan') state.awaiting = id;
    await visit.start({ id, kind, count: null });
  });
}

function stopJob(area) {
  const { id, kind } = state.view.job;
  run(area, 'Stopping…', async (visit) => {
    await visit.cancel(id);
    if (kind !== 'plan') {
      state.stage = 'plan';
      state.focus = 'stage:plan';
    }
  });
}

// A new id every time, because a job keeps the plan it was started with.
function write(kind) {
  state.checked = true;
  const problems = planProblems(state.form);
  const [first] = Object.keys(problems);
  if (first) {
    state.focus = `plan:${first}`;
    render();
    return;
  }
  run('plan', kind === 'import' ? 'Reading your set…' : 'Starting to write…', async (visit) => {
    await visit.plan(planOf(state.form, state.view.plan));
    await visit.start({ id: StudioKit.uuid(), kind, count: null });
    state.stage = 'write';
    state.focus = 'stage:write';
  });
}

function openSet() {
  const { id } = state.view.job;
  run('write', 'Opening the set…', async (visit) => {
    await visit.offer({ job: id, parts: null });
  });
}

// ---- the plan as a form

const valuesOf = (text) => [...new Set(text.split(',').map((value) => value.trim()).filter(Boolean))];

function formOf(plan, sentence = '') {
  return {
    task: plan?.task ?? sentence,
    input_style: plan?.input_style ?? '',
    answer_style: plan?.answer_style ?? '',
    guidance: plan?.guidance ?? '',
    axes: (plan?.axes ?? []).map((axis) => ({ name: axis.name, values: axis.values.join(', ') })),
    count: plan?.count ?? DEFAULT_COUNT,
  };
}

function planOf(form, base) {
  return {
    task: form.task.trim(),
    input_style: form.input_style.trim(),
    answer_style: form.answer_style.trim(),
    guidance: form.guidance.trim(),
    axes: form.axes.map((axis) => ({ name: axis.name.trim(), values: valuesOf(axis.values) })),
    checks: base?.checks ?? [],
    waiting: base?.waiting ?? [],
    count: Number(form.count),
  };
}

// Keyed by the fid of the field to fix, in the order the form shows them.
function planProblems(form) {
  const found = {};
  if (!form.task.trim()) found.task = 'Say what the assistant is asked to do.';
  const names = form.axes.map((axis) => axis.name.trim().toLowerCase());
  form.axes.forEach((axis, index) => {
    const values = valuesOf(axis.values);
    if (!names[index]) found[`axis:${index}:name`] = 'Give this tag a name, or remove it.';
    else if (names.indexOf(names[index]) !== index) found[`axis:${index}:name`] = 'Two tags have this name. Rename one of them.';
    else if (values.length < MIN_VALUES) found[`axis:${index}:values`] = 'A tag needs at least 2 values, with a comma between them.';
    else if (values.length > MAX_VALUES) found[`axis:${index}:values`] = `A tag can have ${MAX_VALUES} values at most. This one has ${values.length}.`;
  });
  const n = Number(form.count);
  if (!Number.isInteger(n) || n < 1 || n > MAX_COUNT) found.count = `Choose a whole number from 1 to ${MAX_COUNT}.`;
  return found;
}

function writeLabel() {
  const n = Number(state.form.count);
  return Number.isInteger(n) && n >= 1 && n <= MAX_COUNT ? `Write ${count(n, 'example', 'examples')}` : 'Write the examples';
}

// Typing a number must not redraw the form, or the caret would jump.
function countChanged() {
  for (const chip of els.main.querySelectorAll('[data-count]')) {
    chip.setAttribute('aria-pressed', String(Number(state.form.count) === Number(chip.dataset.count)));
  }
  const button = els.main.querySelector('[data-fid="write"]');
  if (button) button.textContent = writeLabel();
}

// ---- pieces

function areaNote(area) {
  return [
    state.busy?.area === area ? h('p', { class: 'saving' }, state.busy.say) : null,
    state.told[area] ? h('p', { class: 'told' }, state.told[area]) : null,
    state.said[area] ? h('p', { class: 'error', role: 'alert' }, state.said[area]) : null,
  ];
}

// What the person types cannot change while an action that sends it is on its way.
const sending = () => Boolean(state.busy);

function jobFailure(job, area) {
  return h(
    'div',
    { class: 'error', role: 'alert' },
    h('p', null, job.error || job.say),
    h('button', { type: 'button', class: 'btn', disabled: Boolean(state.busy), 'data-fid': 'again', onclick: () => runAgain(area) }, 'Run again'),
  );
}

function jobProgress(job, area) {
  return h(
    'div',
    { class: 'job' },
    h('p', { class: 'job-title' }, StudioKit.JOB[job.kind]),
    job.steps.length ? StudioKit.stepsView(job) : h('p', null, job.say),
    state.said.poll ? h('p', { class: 'muted' }, state.said.poll, ' The page keeps trying.') : null,
    h('p', { class: 'muted' }, 'This can take a few minutes. The work goes on if you close this page.'),
    h('button', { type: 'button', class: 'btn', disabled: Boolean(state.busy), 'data-fid': 'stop', onclick: () => stopJob(area) }, 'Stop'),
  );
}

function pasteBox(role) {
  const box = h('textarea', {
    class: 'note paste',
    rows: '6',
    'data-fid': `${role}:pastebox`,
    'aria-label': role === 'set' ? 'Your eval set as text' : 'Your material as text',
    placeholder: role === 'set' ? 'question,answer\nHow long is a quarter?,12 minutes' : 'Paste the text here.',
    readonly: sending(),
    oninput: (event) => {
      state.paste[role] = event.target.value;
    },
  });
  box.value = state.paste[role];
  const close = () => {
    state.paste[role] = null;
    state.focus = `${role}:paste`;
    render();
  };
  return h(
    'div',
    { class: 'paste-box' },
    box,
    h(
      'div',
      { class: 'actions' },
      h(
        'button',
        { type: 'button', class: 'btn btn-primary', disabled: isOff(), 'data-fid': `${role}:pasteadd`, onclick: () => addPasted(role) },
        role === 'set' ? 'Use this text' : 'Add this text',
      ),
      h('button', { type: 'button', class: 'btn btn-quiet', disabled: sending(), onclick: close }, 'Cancel'),
    ),
  );
}

function fileButtons(role, labels) {
  const open = () => {
    state.paste[role] = '';
    state.focus = `${role}:pastebox`;
    render();
  };
  return h(
    'div',
    { class: 'actions' },
    StudioKit.filePicker(labels.pick, role, {
      multiple: true,
      disabled: isOff(),
      fid: `${role}:pick`,
      onFiles: role === 'set' ? addSetFiles : addMaterialFiles,
    }),
    state.paste[role] === null
      ? h('button', { type: 'button', class: 'btn', disabled: isOff(), 'data-fid': `${role}:paste`, onclick: open }, labels.paste)
      : null,
  );
}

function removeButton(file) {
  return h(
    'button',
    { type: 'button', class: 'btn btn-small', disabled: isOff(), 'data-fid': `remove:${file.id}`, 'aria-label': `Remove ${file.name}`, onclick: () => removeFile(file) },
    'Remove',
  );
}

function setFile(file) {
  const held = state.texts.has(file.name);
  return h(
    'div',
    { class: 'file' },
    h('p', { class: 'file-head' }, h('strong', null, file.name), h('span', { class: 'muted' }, count(file.rows, 'example', 'examples')), removeButton(file)),
    file.problems.length ? h('ul', { class: 'file-problems' }, file.problems.map((problem) => h('li', null, problem))) : null,
    StudioKit.roleClashes(file.columns).map((clash) => h('p', { class: 'warn' }, clash)),
    file.columns.length
      ? [
          h('p', { class: 'muted' }, 'This is how each column is used, with its first values. Change a column if the guess is wrong.'),
          StudioKit.columnsTable(file, held && !isOff() ? (column, role) => remap(file, column, role) : null),
          held ? null : h('p', { class: 'muted' }, 'To change how a column is used, add the file again.'),
        ]
      : null,
  );
}

function setArea() {
  const files = filesOf('set');
  const rows = files.reduce((sum, file) => sum + file.rows, 0);
  return h(
    'section',
    { class: 'extra', 'aria-labelledby': 'set-title' },
    h('h3', { id: 'set-title' }, 'An eval set you already have', h('span', { class: 'optional' }, 'optional')),
    h('p', { class: 'muted' }, 'Questions with their answers, in .csv, .json or .jsonl files of up to 5 MB each. Each row becomes an example.'),
    files.map(setFile),
    files.length > 1 ? h('p', { class: 'file-total' }, `${count(files.length, 'file', 'files')}, ${count(rows, 'example', 'examples')} in all. Every file listed here goes into the set.`) : null,
    fileButtons('set', { pick: files.length ? 'Add another file' : 'Choose a file', paste: 'Paste it instead' }),
    state.paste.set === null ? null : pasteBox('set'),
    areaNote('set'),
  );
}

function materialArea() {
  const files = filesOf('material');
  return h(
    'section',
    { class: 'extra', 'aria-labelledby': 'material-title' },
    h('h3', { id: 'material-title' }, 'Material the answers must agree with', h('span', { class: 'optional' }, 'optional')),
    h('p', { class: 'muted' }, 'Rule books, policies or notes, in .txt, .md, .csv or .json files, or as pasted text. Up to 1 MB of text in total.'),
    h('p', { class: 'muted' }, 'A PDF or a web link cannot be read yet. Copy the text and paste it instead.'),
    files.length
      ? h(
          'ul',
          { class: 'file-list' },
          files.map((file) =>
            h('li', null, h('strong', null, file.name), h('span', { class: 'muted' }, `${file.chars.toLocaleString()} characters`), removeButton(file)),
          ),
        )
      : null,
    fileButtons('material', { pick: files.length ? 'Add more files' : 'Choose files', paste: 'Paste text instead' }),
    state.paste.material === null ? null : pasteBox('material'),
    areaNote('material'),
  );
}

// ---- the three steps

function describeBody() {
  const fixed = state.created;
  const model = state.view?.model ?? state.home?.model ?? null;
  const job = state.view?.job?.kind === 'plan' ? state.view.job : null;
  const hasPlan = Boolean(state.form);
  const noModel = Boolean(model) && !model.connected;
  const sentence = h('textarea', {
    id: 'sentence',
    class: 'note sentence',
    rows: '3',
    readonly: fixed || sending(),
    'data-fid': 'sentence',
    'aria-describedby': 'sentence-hint',
    'aria-invalid': state.said.sentence ? 'true' : null,
    placeholder: 'For example: questions about NBA rules, answered the way a league official would.',
    oninput: (event) => {
      state.sentence = event.target.value;
    },
  });
  sentence.value = state.view?.project.sentence ?? state.sentence;
  const useSample = (text) => {
    state.sentence = text;
    delete state.said.sentence;
    state.focus = 'sentence';
    render();
  };
  return [
    h('label', { class: 'question', for: 'sentence' }, 'What do you want to evaluate?'),
    sentence,
    h(
      'p',
      { id: 'sentence-hint', class: 'muted' },
      fixed
        ? ['This sentence is fixed now that the eval set exists. To change it, ', h('a', { href: '#new' }, 'start a new eval set'), '.']
        : 'One or two sentences. Say what the assistant is asked, and how a good answer reads.',
    ),
    state.said.sentence ? h('p', { class: 'error', role: 'alert' }, state.said.sentence) : null,
    fixed
      ? null
      : h(
          'div',
          { class: 'samples', role: 'group', 'aria-label': 'Sample sentences' },
          h('span', { class: 'muted' }, 'Or start from one of these:'),
          SAMPLES.map((text, index) =>
            h('button', { type: 'button', class: 'chip sample', disabled: sending(), 'data-fid': `sample:${index}`, onclick: () => useSample(text) }, text),
          ),
        ),
    setArea(),
    materialArea(),
    job?.state === 'running' ? jobProgress(job, 'describe') : null,
    job && STOPPED.includes(job.state) ? jobFailure(job, 'describe') : null,
    h(
      'div',
      { class: 'actions' },
      hasPlan
        ? h('button', { type: 'button', class: 'btn btn-primary', disabled: isOff(), 'data-fid': 'continue', onclick: () => go('plan') }, 'Continue to the plan')
        : null,
      h(
        'button',
        { type: 'button', class: `btn${hasPlan || noModel ? '' : ' btn-primary'}`, disabled: isOff() || noModel, 'data-fid': 'draft', onclick: draftPlan },
        hasPlan ? 'Draft the plan again' : 'Draft a plan',
      ),
      hasPlan
        ? null
        : h(
            'button',
            { type: 'button', class: `btn${noModel ? ' btn-primary' : ''}`, disabled: isOff(), 'data-fid': 'own', onclick: ownPlan },
            'Write the plan myself',
          ),
    ),
    noModel ? h('p', { class: 'muted' }, model.why_not, ' You can still write the plan yourself and use your own eval set.') : null,
    areaNote('describe'),
  ];
}

function planText(name, label, hint, problem = '') {
  const id = `plan-${name}`;
  const box = h('textarea', {
    id,
    class: 'note',
    rows: '2',
    'data-fid': `plan:${name}`,
    'aria-describedby': `${id}-hint`,
    'aria-invalid': problem ? 'true' : null,
    readonly: sending(),
    oninput: (event) => {
      state.form[name] = event.target.value;
    },
  });
  box.value = state.form[name];
  return h(
    'div',
    { class: 'plan-field' },
    h('label', { for: id }, label),
    h('p', { id: `${id}-hint`, class: 'muted' }, hint),
    box,
    problem ? h('p', { class: 'field-problem', role: 'alert' }, problem) : null,
  );
}

function tagRow(axis, index, problems) {
  const input = (part, label, value) => {
    const box = h('input', {
      type: 'text',
      'data-fid': `plan:axis:${index}:${part}`,
      'aria-invalid': problems[`axis:${index}:${part}`] ? 'true' : null,
      readonly: sending(),
      oninput: (event) => {
        axis[part] = event.target.value;
      },
    });
    box.value = value;
    return h('label', { class: `axis-${part}` }, h('span', null, label), box);
  };
  const remove = () => {
    state.form.axes.splice(index, 1);
    state.focus = 'plan:addtag';
    render();
  };
  const problem = problems[`axis:${index}:name`] ?? problems[`axis:${index}:values`];
  return h(
    'li',
    { class: 'axis' },
    input('name', 'Tag', axis.name),
    input('values', 'Its values, with a comma between them', axis.values),
    h('button', { type: 'button', class: 'btn btn-small', disabled: sending(), 'aria-label': `Remove the tag ${axis.name.trim() || index + 1}`, onclick: remove }, 'Remove'),
    problem ? h('p', { class: 'field-problem', role: 'alert' }, problem) : null,
  );
}

function tagsEditor(problems) {
  const { axes } = state.form;
  const add = () => {
    axes.push({ name: '', values: '' });
    state.focus = `plan:axis:${axes.length - 1}:name`;
    render();
  };
  return h(
    'fieldset',
    { class: 'tags-editor' },
    h('legend', null, 'Tags'),
    h('p', { class: 'muted' }, 'A tag sorts the examples, for example by difficulty. Every value of a tag gets the same number of examples.'),
    axes.length ? h('ul', { class: 'axes' }, axes.map((axis, index) => tagRow(axis, index, problems))) : null,
    axes.length < MAX_TAGS
      ? h('button', { type: 'button', class: 'btn', disabled: sending(), 'data-fid': 'plan:addtag', onclick: add }, axes.length ? 'Add another tag' : 'Add a tag')
      : h('p', { class: 'muted' }, `A set can have ${MAX_TAGS} tags at most.`),
  );
}

function countField(problem) {
  const input = h('input', {
    type: 'number',
    id: 'plan-count',
    class: 'count',
    min: '1',
    max: String(MAX_COUNT),
    step: '1',
    'data-fid': 'plan:count',
    'aria-invalid': problem ? 'true' : null,
    readonly: sending(),
    oninput: (event) => {
      state.form.count = event.target.value;
      countChanged();
    },
  });
  input.value = String(state.form.count);
  const pick = (n) => {
    state.form.count = n;
    render();
  };
  return h(
    'div',
    { class: 'plan-field' },
    h('label', { for: 'plan-count' }, 'How many examples to write'),
    h(
      'div',
      { class: 'count-row' },
      input,
      h(
        'span',
        { class: 'quick', role: 'group', 'aria-label': 'Quick picks' },
        QUICK_COUNTS.map((n) =>
          h(
            'button',
            { type: 'button', class: 'chip', disabled: sending(), 'aria-pressed': String(Number(state.form.count) === n), 'data-count': n, 'data-fid': `pick:${n}`, onclick: () => pick(n) },
            String(n),
          ),
        ),
      ),
    ),
    problem ? h('p', { class: 'field-problem', role: 'alert' }, problem) : null,
  );
}

function planBody() {
  const { view } = state;
  const problems = state.checked ? planProblems(state.form) : {};
  const { model, job } = view;
  const rows = filesOf('set').reduce((sum, file) => sum + file.rows, 0);
  const waiting = job && job.kind !== 'plan' && job.state === 'ready';
  return [
    h(
      'p',
      { class: 'muted' },
      state.drafted
        ? 'The model drafted this plan from your sentence and your files. Change anything before the examples are written.'
        : 'This is what the examples will look like. Only the first box is needed.',
    ),
    job && job.kind !== 'plan' && job.state === 'cancelled' ? h('p', { class: 'muted' }, 'The last run was stopped. Nothing from it is in the set.') : null,
    waiting
      ? h(
          'p',
          { class: 'warn' },
          'The examples from the last run are still waiting. ',
          h('button', { type: 'button', class: 'linklike', onclick: () => go('write') }, 'Go to them'),
        )
      : null,
    planText('task', 'What is the assistant asked to do?', 'The job in one or two sentences.', problems.task),
    planText('input_style', 'How should the questions read?', 'For example: short, the way a fan would ask.'),
    planText('answer_style', 'How should the answers read?', 'For example: two or three sentences that name the rule.'),
    planText('guidance', 'Anything else to keep in mind', 'Advice for the model. It is not a rule.'),
    tagsEditor(problems),
    countField(problems.count),
    h(
      'div',
      { class: 'actions' },
      h(
        'button',
        {
          type: 'button',
          class: `btn${model.connected ? ' btn-primary' : ''}`,
          disabled: isOff() || !model.connected,
          'data-fid': 'write',
          onclick: () => write('generate'),
        },
        writeLabel(),
      ),
      rows
        ? h(
            'button',
            { type: 'button', class: `btn${model.connected ? '' : ' btn-primary'}`, disabled: isOff(), 'data-fid': 'import', onclick: () => write('import') },
            'Use my set as it is',
          )
        : null,
    ),
    model.connected ? null : h('p', { class: 'muted' }, model.why_not, rows ? '' : ' To go on without a model, add your own eval set in step 1.'),
    model.connected && rows
      ? h(
          'p',
          { class: 'muted' },
          `Writing adds new examples to the ${count(rows, 'example', 'examples')} from your file. “Use my set as it is” writes nothing new.`,
        )
      : null,
    areaNote('plan'),
  ];
}

const readyWords = (job) => `${count(job.written, 'example is', 'examples are')} ready.`;

function writeBody() {
  const { job } = state.view;
  const back = (label) => h('button', { type: 'button', class: 'btn', disabled: Boolean(state.busy), 'data-fid': 'back', onclick: () => go('plan') }, label);
  if (!job || job.kind === 'plan') return [h('p', { class: 'muted' }, 'Nothing is being written yet.'), back('Back to the plan')];
  if (job.state === 'running') return [jobProgress(job, 'write'), areaNote('write')];
  if (STOPPED.includes(job.state)) return [jobFailure(job, 'write'), back('Back to the plan'), areaNote('write')];
  if (job.state !== 'ready') return [h('p', null, 'Stopped. Nothing was written into the set.'), back('Back to the plan')];
  return [
    h(
      'div',
      { class: 'done-box' },
      h('p', { class: 'done-title' }, glyph('✓'), readyWords(job)),
      job.left_out
        ? h(
            'p',
            null,
            `${count(job.left_out, 'more was', 'more were')} left out by a check. You can look at ${job.left_out === 1 ? 'it' : 'them'} in the review.`,
          )
        : null,
      job.failed_asks ? h('p', { class: 'muted' }, job.say) : null,
    ),
    h(
      'div',
      { class: 'actions' },
      h('button', { type: 'button', class: 'btn btn-primary', disabled: Boolean(state.busy), 'data-fid': 'open', onclick: openSet }, 'Open the set'),
      back('Change the plan and write again'),
    ),
    areaNote('write'),
  ];
}

const BODY = table({ describe: describeBody, plan: planBody, write: writeBody });

function summaryOf(stage) {
  if (stage === 'describe') {
    const sets = filesOf('set');
    const material = filesOf('material');
    return [
      `“${state.view?.project.sentence ?? state.sentence}”`,
      sets.length ? ` · ${count(sets.reduce((sum, file) => sum + file.rows, 0), 'example', 'examples')} of your own` : '',
      material.length ? ` · ${count(material.length, 'material file', 'material files')}` : '',
    ];
  }
  // What the server holds, which is what a job is started with. The form can hold changes that are not sent yet.
  const plan = state.view?.plan;
  if (!plan) return ['No plan yet'];
  const tags = plan.axes.map((axis) => axis.name);
  return [`${count(plan.count, 'example', 'examples')} to write`, tags.length ? ` · tags: ${tags.join(', ')}` : ' · no tags'];
}

function stageItem(stage, index, at) {
  const status = index < at ? 'done' : index === at ? 'open' : 'later';
  return h(
    'li',
    { class: `stage stage-${status}`, 'aria-current': status === 'open' ? 'step' : null },
    h(
      'div',
      { class: 'stage-head' },
      h('span', { class: 'stage-n', 'aria-hidden': 'true' }, status === 'done' ? '✓' : String(index + 1)),
      h(
        'h2',
        { tabindex: '-1', 'data-fid': `stage:${stage}` },
        h('span', { class: 'sr-only' }, `Step ${index + 1} of ${STAGES.length}: `),
        STAGE_TITLE[stage],
        status === 'done' ? h('span', { class: 'sr-only' }, ', done') : null,
      ),
      status === 'done'
        ? h(
            'button',
            { type: 'button', class: 'btn btn-small', disabled: isOff(), 'data-fid': `change:${stage}`, 'aria-label': `Change step ${index + 1}`, onclick: () => go(stage) },
            'Change',
          )
        : null,
    ),
    status === 'done' ? h('p', { class: 'stage-summary muted' }, summaryOf(stage)) : null,
    status === 'open' ? h('div', { class: 'stage-body' }, BODY[stage]()) : null,
  );
}

// ---- screens

function onboardScreen() {
  const at = STAGES.indexOf(state.stage);
  return h(
    'div',
    { class: 'onboard' },
    h('h1', null, state.view?.project.name ?? 'New eval set'),
    h('p', { class: 'muted' }, 'Three steps. The model writes a first set, then you review it and say what to change.'),
    h('ol', { class: 'stages' }, STAGES.map((stage, index) => stageItem(stage, index, at))),
  );
}

function projectItem(card) {
  const open = card.stage === 'open';
  const id = encodeURIComponent(card.id);
  const pill = JOB_PILL[card.job] ?? null;
  return h(
    'li',
    null,
    h(
      'a',
      { class: 'project', href: open ? `/p/${id}/` : `#p=${id}`, 'data-fid': `project:${card.id}` },
      h('span', { class: 'project-name' }, card.name),
      card.sentence ? h('span', { class: 'project-sentence' }, card.sentence) : null,
      h(
        'span',
        { class: 'project-facts' },
        open
          ? [
              h('span', null, `Version ${card.version}`),
              h('span', null, count(card.examples, 'example', 'examples')),
              h('span', null, `Trust ${percent(card.trust)}`),
            ]
          : h('span', null, 'Not written yet. Open it to go on.'),
        pill ? h('span', { class: `badge badge-${pill[0]}` }, pill[1]) : null,
      ),
    ),
  );
}

function homeScreen() {
  return h(
    'div',
    { class: 'home' },
    h(
      'div',
      { class: 'home-head' },
      h('h1', null, 'Your eval sets'),
      h('a', { class: 'btn btn-primary', href: '#new', 'data-fid': 'new' }, 'New eval set'),
    ),
    h('ul', { class: 'projects' }, state.home.projects.map(projectItem)),
  );
}

function failedScreen() {
  return h(
    'div',
    { class: 'empty' },
    h('p', { class: 'error', role: 'alert' }, state.error),
    h('div', { class: 'actions' }, h('button', { type: 'button', class: 'btn', onclick: boot }, 'Try again'), h('a', { href: '/' }, 'All eval sets')),
  );
}

const SCREEN = table({
  loading: () => h('p', { class: 'loading', role: 'status' }, 'Opening the studio…'),
  failed: failedScreen,
  home: homeScreen,
  onboard: onboardScreen,
});

function topBar() {
  const model = state.view?.model ?? state.home?.model ?? null;
  return h(
    'div',
    { class: 'top-row' },
    h('a', { class: 'brand', href: '/' }, 'Eval studio'),
    state.screen === 'onboard' && state.home?.projects.length ? h('a', { href: '/' }, 'All eval sets') : null,
    model ? h('div', { class: 'who' }, StudioKit.modelChip(model)) : null,
  );
}

// What a screen reader is told. Errors speak for themselves through role="alert".
function heard() {
  if (state.screen !== 'onboard') return '';
  if (state.busy) return state.busy.say;
  const job = state.view?.job ?? null;
  if (state.stage === 'describe') return job?.kind === 'plan' && job.state === 'running' ? StudioKit.jobHeard(job) : '';
  if (state.stage === 'plan') return state.drafted ? 'The plan is ready. Check it, then write the examples.' : 'The plan is open.';
  if (!job || job.kind === 'plan' || STOPPED.includes(job.state)) return '';
  return job.state === 'ready' ? `${readyWords(job)} Open the set to review it.` : StudioKit.jobHeard(job);
}

function render() {
  StudioKit.keepFocus(() => {
    fill(els.top, topBar());
    fill(els.main, SCREEN[state.screen]());
  });
  document.title = state.screen === 'onboard' ? `${state.view?.project.name ?? 'New eval set'} · Eval studio` : 'Eval studio';
  StudioKit.announce(els.status, heard());
  if (state.focus) {
    const fid = state.focus;
    state.focus = null;
    focusFid(fid);
  }
}

// ---- boot

function stageOf(view) {
  const job = view.job;
  if (job && job.kind !== 'plan' && ['running', 'ready', ...STOPPED].includes(job.state)) return 'write';
  if (job?.kind === 'plan' && job.state === 'running') return 'describe';
  return view.plan ? 'plan' : 'describe';
}

// The part of the address that names a place: "" is the home, "new" a new eval set, "p=<id>" an eval set
// whose setup is not finished. Any other fragment, such as the one of a link inside the page, is not a place.
function routeOf(hash) {
  const route = hash.replace(/^#/, '');
  return route === '' || route === 'new' || route.startsWith('p=') ? route : null;
}

function idOf(route) {
  if (!route.startsWith('p=')) return null;
  try {
    return decodeURIComponent(route.slice(2));
  } catch {
    return null;
  }
}

// One visit starts here. The one before it is left, so nothing it still waits for can land on this one.
async function boot() {
  state.visit?.leave();
  const route = routeOf(location.hash) ?? '';
  const id = idOf(route);
  const visit = StudioKit.visit(id === null ? null : `/p/${encodeURIComponent(id)}`, {
    onView: adopt,
    onError: (message) => {
      state.said.poll = message;
      render();
    },
  });
  Object.assign(state, fresh(), { screen: 'loading', error: '', visit, route, created: id !== null });
  render();
  try {
    // The view of an eval set goes to `adopt`, which opens its setup.
    [state.home] = await Promise.all([visit.home(), id === null ? null : visit.view()]);
  } catch (error) {
    if (error instanceof Gone) return;
    Object.assign(state, { screen: 'failed', error: error.message });
    render();
    return;
  }
  if (id === null) {
    state.screen = route === 'new' || !state.home.projects.length ? 'onboard' : 'home';
    state.focus = state.screen === 'onboard' ? 'sentence' : null;
  }
  render();
}

// Only a change of place starts a new visit. The page's own links to a part of the page do not.
window.addEventListener('hashchange', () => {
  const route = routeOf(location.hash);
  if (route !== null && route !== state.route) boot();
});

// The link to the content moves the focus there and leaves the address alone, so a reload comes back here.
document.querySelector('.skip')?.addEventListener('click', (event) => {
  event.preventDefault();
  els.main.focus({ preventScroll: true });
  els.main.scrollIntoView();
});

boot();
