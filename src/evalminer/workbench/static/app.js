'use strict';

const BATCH_SIZE = 5;
const PAGE_SIZE = 25;
const SEARCH_DELAY_MS = 250;
const TOAST_MS = 6000;
const LIST_CAP = 8;
const BATCH_TRIES = 3;

// Under /p/<id>/ this page is one project of the eval studio. Every route then lives under that prefix,
// and a model wrote the set from a plan. At any other address it is the workbench for one mined run.
const BASE = location.pathname.match(/^\/p\/[^/]+/)?.[0] ?? '';
const STUDIO = BASE !== '';
// The words for a mined run, or the words for a studio project.
const either = (mined, studio) => (STUDIO ? studio : mined);

// A tag, a check or a column can have any name, "constructor" included. So the page's own words sit in
// tables with no inherited names, what the server sends is parsed into objects of the same kind, and a map
// the page builds from such names is a `dict`. See the lookups in studio-kit.js.
const { table, dict } = StudioKit;
const NONE = table({});

// A studio project has one stream of examples in place of the Review and Dataset screens.
const TABS = table(either({ review: 'Review', dataset: 'Dataset', policy: 'Policy' }, { stream: 'Examples', policy: 'Policy' }));
const KIND = table({
  case: ['example', 'examples'],
  claim: either(['claim', 'claims'], ['answer', 'answers']),
  draft: ['left-out candidate', 'left-out candidates'],
});
const LANE = table({
  spot: 'Spot check',
  audit: either('Rule check', 'Lesson check'),
  cover: either('New ground', 'Not judged yet'),
  leftout: either('Left-out check', 'Left out by a check'),
  direct: 'Opened by you',
});
const ACTOR = table({ person: 'Person', agent: 'Agent', system: 'System' });
const REFUSAL_TITLE = table({
  stale: 'This page is out of date',
  unknown_item: either('That item is no longer in the run', 'That example is no longer in the set'),
  revision: 'This item already has a judgement',
  clash: either('This rule clashes with another rule', 'This lesson clashes with another lesson'),
  no_effect: 'This change would do nothing',
  budget: either('The rule list is full', 'The lesson list is full'),
  born_contested: either('This rule disagrees with earlier judgements', 'This lesson disagrees with earlier judgements'),
  contested: either('A rule needs your decision first', 'A lesson needs your decision first'),
  invalid: 'This change is not valid',
});

const els = Object.fromEntries(
  ['top', 'banner', 'main', 'drawer', 'panel', 'toast'].map((id) => [id, document.getElementById(id)]),
);

// ---- api

class ApiError extends Error {}

async function call(method, path, body) {
  const init = { method, cache: 'no-store', headers: { Accept: 'application/json' } };
  if (body !== undefined) {
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch(BASE + path, init);
  } catch {
    throw new ApiError('The workbench did not answer. Check that it is still running, then try again.');
  }
  const data = await response
    .text()
    .then(StudioKit.parse)
    .catch(() => null);
  return { status: response.status, data };
}

function failure(status, data, fallback) {
  return new ApiError(data && typeof data.say === 'string' ? data.say : `${fallback} (error ${status}).`);
}

async function get(path) {
  const { status, data } = await call('GET', path);
  if (status !== 200 || data === null) throw failure(status, data, 'The workbench could not answer');
  return data;
}

const api = {
  state: () => get('/api/state'),
  batch: (k, passed = []) => get(`/api/batch?k=${k}${passed.map((key) => `&skip=${encodeURIComponent(key)}`).join('')}`),
  card: (key) => get(`/api/card/${encodeURIComponent(key)}`),
  items: (params) => get(`/api/items?${params}`),
  policy: () => get('/api/policy'),
  versions: () => get('/api/versions'),
  diff: (from, to) => get(`/api/diff?from=${from}&to=${to}`),
  handoff: () => get('/api/handoff'),
  async preview(change) {
    const { status, data } = await call('POST', '/api/preview', change);
    if (status !== 200 || data === null) throw failure(status, data, 'The preview could not be made');
    return data;
  },
};

let sending = 0;
let refreshing = 0;

// The page writes through one channel, one change at a time:
//   idle       nothing is on its way.
//   sending    a change is on its way.
//   unsettled  the answer never came, so the change may or may not be recorded. Only that same
//              change may be sent again. The workbench answers a repeated change with its first receipt.
// Buttons that change the dataset are off unless the channel is idle and the screen is up to date.
const isBusy = () => sending > 0 || refreshing > 0 || state.unsettled !== null;

async function post(change) {
  try {
    const { status, data } = await call('POST', '/api/commit', change);
    if (status === 200 && data) return { receipt: data };
    // The engine refuses with a reason and its ways out. The studio refuses with one sentence.
    if (status === 409 && data && typeof data.reason === 'string') return { refusal: data };
    const message = failure(status, data, 'The workbench did not confirm the change').message;
    return status === 200 || status >= 500 ? { unknown: message } : { rejected: message };
  } catch (error) {
    return { unknown: error.message };
  }
}

// A change is sent exactly as it was built. The answer is one of four things:
//   receipt   it is recorded.
//   refusal   the workbench refused it. It is not recorded.
//   rejected  the request itself was wrong. It is not recorded, and sending it again will not help.
//   unknown   no answer, or an error after the change may already be recorded.
// `again` sends the same change once more, from wherever the expert is.
async function send(change, again) {
  if (sending > 0) return { rejected: 'Another change is on its way. Wait for it, then do this again.' };
  if (state.unsettled && state.unsettled.change !== change) {
    return { rejected: 'Your last change is not confirmed yet. Try that one again first.' };
  }
  sending += 1;
  const result = await post(change);
  sending -= 1;
  state.unsettled = result.unknown ? { change, again } : null;
  if (result.receipt) absorb(result.receipt);
  return result;
}

// ---- state

const slot = () => ({ status: 'idle', data: null, error: '', ticket: 0 });
// A studio example has one answer, so its Dataset screen lists answers only.
const blankFilters = () => ({ kind: either('', 'claim'), decision: '', by: '', waiting: false, q: '', facets: [] });

const state = {
  tab: either('review', 'stream'),
  boot: slot(),
  head: null,
  review: { batch: slot(), open: 0, stale: new Set(), refresh: 0, passed: new Set() },
  items: {
    filters: blankFilters(),
    picking: '',
    offset: 0,
    page: slot(),
  },
  compare: { from: null, to: null, shown: null, diff: slot() },
  policy: slot(),
  handoff: slot(),
  versions: slot(),
  drawer: null,
  panel: null,
  drafts: new Map(),
  flows: new Map(),
  offers: new Map(),
  unsettled: null,
  open: new Set(),
  retiring: null,
  tidy: { ticket: null },
  exporting: { busy: false, message: '', pending: null, done: null },
  note: { text: '', busy: false, message: '', pending: null, saved: null },
  rebase: { busy: false, message: '', pending: null },
  // Only a studio project fills this. `view` is the StudioView every studio route answers with.
  //   doing    the one studio call that is on its way. { area, say }
  //   said     the server's words for the last call that failed, by area.
  //   adding   how many examples to write, and the text of each set file added on this visit, by name.
  studio: {
    view: null,
    error: '',
    doing: null,
    said: {},
    adding: { count: 10, texts: new Map() },
    dropping: null,
    forgetting: null,
    tags: slot(),
  },
};

// state.flows holds what is going on with one judged part, by its key:
//   confirm  the expert asked for a call that needs a second click. { decision, edited, moved }
//   saving   a change is on its way. { items }
//   unknown  the answer never came. { change, sent, message }. Only the same change may be sent again.
//   unsaved  the change was refused or rejected. { message }. What was typed stays in the draft.
//   saved    { receipt, ticket, applied, leftover, handoff }
// A holder ({ busy, message, pending }) does the same for a button that sends one change: `pending`
// is the change whose answer never came. A ticket ({ id, busy, message, change }) does it for a
// suggested change.

async function load(target, fetcher) {
  const ticket = ++target.ticket;
  target.status = 'loading';
  try {
    const data = await fetcher();
    if (ticket !== target.ticket) return false;
    Object.assign(target, { status: 'ready', data, error: '' });
  } catch (error) {
    if (ticket !== target.ticket) return false;
    Object.assign(target, { status: 'error', error: error.message });
  }
  return true;
}

function uuid() {
  if (crypto.randomUUID) return crypto.randomUUID();
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, '0')).join('');
}

function newChange(parts) {
  return {
    id: uuid(),
    base: state.head.seq,
    judgements: [],
    add_rules: [],
    retire_rules: [],
    requests: [],
    rebase: null,
    export: false,
    ...parts,
  };
}

// The head only moves forward: an answer from before the latest change never replaces a newer one.
function absorb({ seq, version, health }) {
  const head = state.head;
  if (seq < head.seq) return;
  const moved = seq !== head.seq;
  Object.assign(head, { seq, version, health });
  if (moved) seqMoved();
}

function adopt(view) {
  const head = state.head;
  if (head && view.seq < head.seq) return;
  state.head = view;
  if (!head || view.seq !== head.seq) seqMoved();
}

// Whatever was worked out for the earlier dataset has to be worked out again.
function seqMoved() {
  state.offers.clear();
  for (const flow of state.flows.values()) {
    if (flow.phase === 'confirm') flow.moved = true;
  }
  const retiring = state.retiring;
  if (retiring && !retiring.busy && !retiring.pending) startRetire(retiring.view);
}

function draftOf(key) {
  if (!state.drafts.has(key)) state.drafts.set(key, { text: '', reasons: new Set(), edits: dict() });
  return state.drafts.get(key);
}

const draftKey = (draft) => JSON.stringify([draft.text, [...draft.reasons].sort(), Object.entries(draft.edits).sort()]);
const draftIsEmpty = (draft) => !draft.text.trim() && !draft.reasons.size && !Object.keys(draft.edits).length;

function added(before, after) {
  const seen = [...before];
  return after.filter((entry) => {
    const at = seen.indexOf(entry);
    if (at === -1) return true;
    seen.splice(at, 1);
    return false;
  });
}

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

function keepFocus(work) {
  const active = document.activeElement;
  const fid = active?.dataset?.fid;
  const caret = fid && active.matches('textarea, input[type="search"]') ? [active.selectionStart, active.selectionEnd] : null;
  work();
  if (!fid || document.activeElement?.dataset?.fid === fid) return;
  const next = focusFid(fid);
  if (next && caret) next.setSelectionRange(...caret);
}

const layers = [];

function focusFid(fid) {
  const layer = layers[layers.length - 1] ?? document;
  const target = [...layer.querySelectorAll('[data-fid]')].find((el) => el.dataset.fid === fid);
  target?.focus({ preventScroll: true });
  return target ?? null;
}

function focusMark() {
  const active = document.activeElement;
  return !active || active === document.body ? null : (active.dataset.fid ?? active);
}

// After a wait for the workbench, focus moves only when the expert has not gone on to another control.
function settleFocus(mark, fid) {
  const now = focusMark();
  if (now === null || now === mark) focusFid(fid);
}

function repaint(id, region) {
  const el = document.getElementById(id);
  if (el) keepFocus(() => fill(el, region()));
}

const hostId = () => (els.drawer.open ? 'drawer' : 'review');
const kindOf = (key) => key.slice(0, key.indexOf(':'));
const count = (n, one, many) => `${n} ${n === 1 ? one : many}`;
const words = (name) => String(name).replace(/_/g, ' ');
const title = (text) => text.charAt(0).toUpperCase() + text.slice(1);
const sentence = (text) => (/[.!?]$/.test(text.trim()) ? text.trim() : `${text.trim()}.`);
const percent = (share) => `${Math.floor(share * 100 + 1e-9)}%`;
const glyph = (mark) => h('span', { class: 'glyph', 'aria-hidden': 'true' }, mark);
const kbd = (key) => h('kbd', null, key);
const field = (label, control, extra = '') => h('label', { class: `field ${extra}` }, h('span', null, label), control);
const block = (heading, ...children) => h('section', { class: 'block' }, h('h2', null, heading), children);

const timeFormat = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' });

function timeEl(iso) {
  const date = new Date(iso);
  return h('time', { datetime: iso }, Number.isNaN(date.getTime()) ? iso : timeFormat.format(date));
}

function link(url, label = url) {
  const safe = typeof url === 'string' && (url.startsWith('http://') || url.startsWith('https://'));
  return safe ? h('a', { href: url, target: '_blank', rel: 'noopener noreferrer' }, label) : h('span', { class: 'muted' }, url);
}

function choose(options, value, onchange, attrs = {}) {
  const select = h(
    'select',
    { ...attrs, onchange: (event) => onchange(event.target.value) },
    options.map(([option, label]) => h('option', { value: option }, label)),
  );
  select.value = value;
  return select;
}

function disclosure(id, summary, content, onOpen, extra = '') {
  const details = h(
    'details',
    { class: `disclosure ${extra}`, open: state.open.has(id) },
    h('summary', { 'data-fid': `more:${id}` }, summary),
    content,
  );
  details.addEventListener('toggle', () => {
    if (details.open) state.open.add(id);
    else state.open.delete(id);
    if (details.open && onOpen) onOpen();
  });
  return details;
}

function loadable(target, { ready, loading, retry }) {
  const failed =
    target.status === 'error'
      ? h(
          'div',
          { class: 'error', role: 'alert' },
          h('p', null, target.error),
          retry ? h('button', { type: 'button', class: 'btn', onclick: retry }, 'Try again') : null,
        )
      : null;
  if (target.data !== null) return [failed, ready(target.data)];
  return failed ?? h('p', { class: 'loading', role: 'status' }, loading);
}

function copyButton(text) {
  const button = h('button', { type: 'button', class: 'btn btn-small' }, 'Copy');
  button.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(text);
      button.textContent = 'Copied';
    } catch {
      button.textContent = 'Select the text to copy it';
    }
  });
  return button;
}

let toastTimer = 0;

function toast(message) {
  els.toast.textContent = message;
  els.toast.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    els.toast.hidden = true;
  }, TOAST_MS);
}

// ---- wording

function facetLabel(name) {
  for (const facets of Object.values(state.head.facets)) {
    const facet = facets.find((entry) => entry.name === name);
    if (facet) return labelOf(facet);
  }
  return words(name);
}

// A lesson on a check the model reads comes from the engine as a tag with a value. "names the season is no" says little.
const failsWords = (name) => `it fails the check “${words(name)}”`;
function termWords(term) {
  const fails = STUDIO && term.values.length === 1 && studioChecks().some((check) => check.name === term.facet && check.bad === term.values[0]);
  return fails ? failsWords(term.facet) : `${facetLabel(term.facet)} is ${term.values.join(' or ')}`;
}

// `ships` says whether the item is in the exported set. A row and a part carry it. A flip carries it
// before and after.
function outcomeWords(outcome, { kind = null, ships = null, why = '', minedOut = false, reviewer = null, flip = false } = {}) {
  if (outcome.waiting) return { tone: 'wait', mark: '…', text: either('Waiting for the miner', 'Waiting for the next version') };
  const source = outcome.by.startsWith('rule:') ? 'rule' : outcome.by;
  const judge = reviewer === null ? 'a judgement' : reviewer === state.head.reviewer ? 'you' : reviewer;
  if (outcome.decision === 'in') {
    if (ships === false) {
      const held = table({ judgement: `Kept by ${judge}`, rule: either('Kept by a rule', 'Kept by a lesson') })[source] ?? either('In the answer', 'Kept');
      return { tone: 'held', mark: '○', text: `${held}, example left out` };
    }
    const where = ships || kind !== 'claim' ? 'In the set' : either('In the answer', 'In the set');
    const how = table({ judgement: `kept by ${judge}`, rule: either('changed by a rule', 'changed by a lesson') })[source];
    return { tone: 'in', mark: '✓', text: how ? `${where}, ${how}` : where };
  }
  const leftOut = either('Left out by the miner', 'Left out by a check');
  // A studio diff gives an example that is new the outcome of one that was left out. It was just not there.
  const miner = STUDIO && flip ? 'Not in the set' : why ? `${leftOut}: ${why}` : leftOut;
  const text = table({
    judgement: `Left out by ${judge}`,
    rule: either('Left out by rule', 'Left out by a lesson'),
    mined: miner,
    empty: minedOut ? miner : either('Left out: its answer is empty', 'Left out with its answer'),
  })[source];
  return { tone: 'out', mark: '–', text: text ?? 'Left out' };
}

const badge = ({ tone, mark, text }) => h('span', { class: `badge badge-${tone}` }, glyph(mark), text);
const outcomeBadge = (outcome, context) => badge(outcomeWords(outcome, context));

const partContext = (part) => ({
  kind: part.kind,
  ships: part.ships,
  why: part.mined.why,
  minedOut: part.mined.decision === 'out',
  reviewer: part.judged?.reviewer ?? null,
});
const rowContext = (row, reviewer = null) => ({ kind: row.kind, ships: row.ships, reviewer });

const DECIDER = table({
  judgement: 'a judgement',
  rule: either('a rule', 'a lesson'),
  mined: either('the miner', 'a check'),
  empty: either('its empty answer', 'its answer'),
});
const deciderWords = (outcome) => DECIDER[outcome.by.startsWith('rule:') ? 'rule' : outcome.by] ?? 'the workbench';

function ruleNote(outcome) {
  if (!outcome.by.startsWith('rule:')) return null;
  const view = state.policy.data?.rules.find((entry) => entry.rule.id === outcome.by.slice(5));
  return view ? h('p', { class: 'rule-note muted' }, either('The rule: ', 'The lesson: '), readable(view.say)) : null;
}

const VERDICT = table({
  kept: table({ in: 'kept this', out: 'left this out' }),
  candidate: table({ in: 'said this should be in', out: 'agreed to leave this out' }),
});

function judgementWords(judgement, { reviewer, at, on_version: version }, verdict = VERDICT.kept) {
  const subject = reviewer === state.head.reviewer ? 'You' : reviewer;
  const edits = Object.entries(judgement.edits).map(([name, value]) => `${facetLabel(name)} set to ${value}`);
  return h(
    'div',
    { class: 'judged' },
    h(
      'p',
      null,
      h('strong', null, `${subject} ${verdict[judgement.decision]}`),
      edits.length ? `, with ${edits.join(' and ')}` : '',
      ' · ',
      timeEl(at),
      h('span', { class: 'muted' }, ` · ${either('dataset v', 'version ')}${version}`),
    ),
    judgement.text ? h('blockquote', null, judgement.text) : h('p', { class: 'muted' }, 'No words given.'),
    judgement.reasons.length ? h('p', { class: 'muted' }, 'Because ', judgement.reasons.map(termWords).join(', ')) : null,
  );
}

function setWords(diff) {
  const moved = ([before, after]) => (before === after ? `${after}, unchanged` : `${before} → ${after}`);
  return `Examples in the set: ${moved(diff.cases_in)}.${either(` Claims: ${moved(diff.claims_in)}.`, '')}`;
}

const editWords = (edits) => edits.map(([name, value]) => `${facetLabel(name)} set to ${value}`).join(' and ');

// The unjudged examples that become empty are among the changed items. An example the reviewer kept is not, so
// with one of those the sentence counts every example that leaves and says nothing about "them".
function emptiedWords(changed, emptied, kept = 0) {
  if (!emptied && !kept) return 'No example becomes empty';
  if (kept) return `${count(emptied + kept, 'example becomes empty and leaves', 'examples become empty and leave')} the set`;
  if (emptied === 1) return `${changed === 1 ? 'It is' : '1 of them is'} an example that becomes empty and leaves the set`;
  return `${emptied === changed ? 'They are' : `${emptied} of them are`} examples that become empty and leave the set`;
}

// A judgement that disagrees with a rule stays as judged. The one that does not is an example the reviewer
// kept when the rule leaves out every claim it still had: `stands` is false and the example is not in the set.
// It may have been out already under an older rule, so the sentence says where it ends, not that it leaves now.
// How many examples leave now is said once, by `emptiedWords` and `leavingWords`.
// An example that two rules empty together is one judgement and one example, listed under each rule.
// When one rule empties it and another only disagrees with it, the one that empties it is the one to show.
const distinctRows = (exceptions) => {
  const rows = new Map();
  for (const entry of exceptions) {
    const seen = rows.get(entry.row.key);
    if (!seen || (seen.stands !== false && entry.stands === false)) rows.set(entry.row.key, entry);
  }
  return [...rows.values()];
};
const fallen = (exceptions) => distinctRows(exceptions).filter((entry) => entry.stands === false).length;

function disagreeWords(exceptions) {
  const against = distinctRows(exceptions).length;
  const emptied = fallen(exceptions);
  if (!against) return 'No earlier judgement disagrees';
  if (!emptied) return `${count(against, 'earlier judgement disagrees and stays', 'earlier judgements disagree and stay')} as judged`;
  const ends = either(
    count(emptied, 'kept example ends with no claim and is', 'kept examples end with no claim and are'),
    count(emptied, 'kept example ends with no answer and is', 'kept examples end with no answer and are'),
  );
  return `${count(against, 'earlier judgement disagrees', 'earlier judgements disagree')}. ${ends} not in the set`;
}

const leavingWords = (emptied) => (emptied ? `${count(emptied, 'example leaves', 'examples leave')} the set` : 'No example leaves the set');

function proposalFacts(proposal) {
  // A studio example that leaves or returns takes two flips: its answer, and the example itself.
  const examples = proposal.flips - proposal.cases_emptied - (proposal.cases_returned || 0);
  const kept = proposal.kept_emptied || 0;
  return [
    either(`Changes ${count(proposal.flips, 'item', 'items')} you have not judged`, `Changes ${count(examples, 'example', 'examples')} you have not judged`),
    either(emptiedWords(proposal.flips, proposal.cases_emptied, kept), leavingWords(proposal.cases_emptied + kept)),
    proposal.confirms
      ? count(proposal.confirms, 'earlier judgement agrees', 'earlier judgements agree')
      : 'No earlier judgement agrees',
    disagreeWords(proposal.exceptions),
  ];
}

// The same facts for a proposal that was suggested on an earlier dataset, read from a preview made now.
function diffFacts(diff) {
  const { changed } = splitFlips(diff);
  const emptied = changed.filter((flip) => flip.after.by === 'empty' && flip.before.decision === 'in').length;
  if (STUDIO) return [`Changes ${count(listedFlips(changed).length, 'example', 'examples')}`, leavingWords(emptied), disagreeWords(diff.exceptions)];
  return [`Changes ${count(changed.length, 'item', 'items')}`, emptiedWords(changed.length, emptied), disagreeWords(diff.exceptions)];
}

// ---- shared pieces

const contentKey = (outcome) => JSON.stringify([outcome.decision, outcome.waiting, Object.entries(outcome.edits).sort()]);

const shipsMoved = (flip) => flip.ships[0] !== flip.ships[1];

// A diff lists every item whose outcome or place in the exported set differs. Two kinds are told apart here:
//   changed  the decision, the waiting state or a corrected field differs, or a claim leaves or returns
//            with its example. The set changes.
//   who      the item is in or out exactly as before. Only what decides it differs.
function splitFlips(diff) {
  const changed = [];
  const who = [];
  for (const flip of diff.flips) (contentKey(flip.before) === contentKey(flip.after) && !shipsMoved(flip) ? who : changed).push(flip);
  return { changed, who };
}

const diffIsQuiet = (diff) =>
  ![diff.flips, diff.exceptions, diff.orphans, diff.rulings_met, diff.dropped_rules, diff.rewritten, diff.edits_dropped].some((list) => list.length);

// A row carries the mined values in `facets` and the corrections in `outcome.edits`.
function facetTags(row) {
  const edits = row.outcome.edits;
  const names = (state.head.facets[row.kind] ?? []).map((facet) => facet.name);
  const corrected = Object.keys(edits);
  const plain = names.filter((name) => name in row.facets && !(name in edits)).slice(0, Math.max(0, 3 - corrected.length));
  return h(
    'span',
    { class: 'tags' },
    corrected.map((name) =>
      h(
        'span',
        { class: 'tag tag-edited' },
        `${facetLabel(name)}: ${edits[name]}`,
        h('span', { class: 'tag-was' }, name in row.facets ? `, corrected from ${row.facets[name]}` : ', corrected'),
      ),
    ),
    plain.map((name) => h('span', { class: 'tag' }, `${facetLabel(name)}: ${row.facets[name]}`)),
  );
}

function opener(key, focus, label) {
  return h('button', { type: 'button', class: 'linklike', 'data-fid': `open:${focus}`, onclick: () => openDrawer(key, focus) }, shortHeading(label));
}

// A diff does not carry the mined values, so a correction names the earlier correction or says "the mined value".
function correctionWords(before, after) {
  const names = [...new Set([...Object.keys(before.edits), ...Object.keys(after.edits)])];
  return names
    .filter((name) => before.edits[name] !== after.edits[name])
    .map((name) => {
      const label = title(facetLabel(name));
      if (!(name in after.edits)) return `${label} back to the ${either('mined', 'original')} value, was ${before.edits[name]}`;
      if (!(name in before.edits)) return `${label} corrected from the ${either('mined', 'original')} value to ${after.edits[name]}`;
      return `${label} corrected to ${after.edits[name]}, was ${before.edits[name]}`;
    });
}

// After a re-mine a judged item can be gone from the run. The diff then gives it the outcome of an
// item the miner left out, which is not what happened to it. Its fate says what did.
const FATE = table({
  met: { tone: 'in', mark: '✓', text: either('Included by the miner now', 'In the set now') },
  gone: { tone: 'out', mark: '–', text: either('No longer in the run', 'No longer in the set') },
});

function fates(diff) {
  const met = new Set(diff.rulings_met.map((row) => row.key));
  return new Map(diff.orphans.map((row) => [row.key, met.has(row.key) ? FATE.met : FATE.gone]));
}

function becomes(flip, fate = null) {
  const { before, after } = flip;
  const kind = kindOf(flip.key);
  const was = { kind, ships: flip.ships[0], flip: true };
  const now = { kind, ships: flip.ships[1], flip: true };
  if (fate) {
    return h(
      'span',
      { class: 'flip-change' },
      outcomeBadge(before, was),
      h('span', { 'aria-hidden': 'true' }, '→'),
      h('span', { class: 'sr-only' }, 'becomes'),
      badge(fate),
    );
  }
  const corrections = correctionWords(before, after).map((text) => h('span', { class: 'correction' }, text));
  if (before.decision === after.decision && before.waiting === after.waiting) {
    const who =
      deciderWords(before) === deciderWords(after)
        ? either('decided by a different rule now', 'decided by a different lesson now')
        : `now decided by ${deciderWords(after)}, was ${deciderWords(before)}`;
    const moved = shipsMoved(flip) ? `${flip.ships[1] ? 'Returns to' : 'Leaves'} the set with its example` : null;
    return h(
      'span',
      { class: 'flip-change' },
      outcomeBadge(after, now),
      corrections,
      corrections.length && !moved ? null : h('span', { class: 'muted' }, moved ?? who),
    );
  }
  return h(
    'span',
    { class: 'flip-change' },
    outcomeBadge(before, was),
    h('span', { 'aria-hidden': 'true' }, '→'),
    h('span', { class: 'sr-only' }, 'becomes'),
    outcomeBadge(after, now),
    corrections,
  );
}

function rowList(rows) {
  return h(
    'ul',
    { class: 'rows' },
    rows.map((row) => h('li', { class: 'row' }, opener(row.card, row.key, row.heading), outcomeBadge(row.outcome, rowContext(row)), facetTags(row))),
  );
}

// The row of one judgement that disagrees. A keep on an example does not hold against a rule on its claims, and
// `stands` is false for it. The row says only that, which is true of a proposed rule, a refused one and one in
// force. Where the example is, the outcome badge says, for the state the row was made in.
function exceptionRow(exception) {
  const { row } = exception;
  return h(
    'li',
    { class: 'exception' },
    h('div', { class: 'row' }, opener(row.card, row.key, row.heading), outcomeBadge(row.outcome, rowContext(row, exception.reviewer))),
    judgementWords(exception.judged, exception),
    exception.stands === false
      ? h(
          'p',
          { class: 'muted' },
          either(
            'This keep is on the example, and the rule is about its claims. A keep on an example does not keep its claims. To hold a claim against a rule, keep the claim itself.',
            'This keep is on the example, and the lesson is about its answer. A keep on an example does not keep its answer. To hold the answer against a lesson, keep the answer itself.',
          ),
        )
      : null,
  );
}

const flipRow = (fate) => (flip) => h('li', { class: 'flip' }, opener(flip.key, flip.key, flip.heading), becomes(flip, fate.get(flip.key)));

function capped(id, entries, draw, kind) {
  if (entries.length <= LIST_CAP) return h('ul', { class: kind }, entries.map(draw));
  const rest = entries.slice(LIST_CAP);
  return [
    h('ul', { class: kind }, entries.slice(0, LIST_CAP).map(draw)),
    disclosure(`rest:${id}`, `Show the other ${rest.length}`, h('ul', { class: kind }, rest.map(draw))),
  ];
}

function diffSummary(diff) {
  const moved = ([before, after]) => (before === after ? `${after}, unchanged` : `${before} → ${after}`);
  const { changed } = splitFlips(diff);
  const listed = new Set(changed.map((flip) => entryOf(flip.key)));
  const total = listed.size;
  const reworded = new Set(diff.rewritten.map((row) => entryOf(row.key)).filter((entry) => !listed.has(entry))).size;
  const quiet = reworded
    ? either(count(reworded, 'item reads differently', 'items read differently'), count(reworded, 'example reads differently', 'examples read differently'))
    : either('No item changes', 'No example changes');
  return h(
    'p',
    { class: 'diff-summary' },
    h('span', null, 'Examples in the set: ', h('strong', null, moved(diff.cases_in))),
    STUDIO ? null : h('span', null, 'Claims: ', h('strong', null, moved(diff.claims_in))),
    h('span', null, total ? either(count(total, 'item changes', 'items change'), count(total, 'example changes', 'examples change')) : quiet),
    total && reworded ? h('span', null, count(reworded, 'more reads differently', 'more read differently')) : null,
  );
}

// The numbers, then every item whose place in the set changes, then one quiet line for the items
// that only changed hands.
function diffChanges(diff, id) {
  const { changed, who } = splitFlips(diff);
  const same = listedFlips(who);
  const quiet = STUDIO ? quietWords(same) : `${count(same.length, 'item stays as it is', 'items stay as they are')}. Only what decides ${same.length === 1 ? 'it' : 'them'} changes.`;
  const row = flipRow(fates(diff));
  return [
    diffSummary(diff),
    changed.length ? capped(`flips:${id}`, listedFlips(changed), row, 'flips') : null,
    who.length ? disclosure(`who:${id}`, quiet, h('ul', { class: 'flips' }, same.map(row)), null, 'quiet') : null,
  ];
}

function diffView(diff, id, heading) {
  const dropped = diff.dropped_rules.length;
  const met = new Set(diff.rulings_met.map((row) => row.key));
  const gone = diff.orphans.filter((row) => !met.has(row.key));
  return h(
    'div',
    { class: 'diff' },
    heading ? h('h3', null, heading) : null,
    diffChanges(diff, id),
    diff.exceptions.length
      ? [
          h('p', { class: 'label' }, 'Earlier judgements that disagree.'),
          h('ul', { class: 'exceptions' }, distinctRows(diff.exceptions).map(exceptionRow)),
        ]
      : null,
    diff.edits_dropped.length
      ? [
          h(
            'p',
            { class: 'label' },
            `Corrections on ${count(diff.edits_dropped.length, 'item', 'items')} do not fit the choices in the new ${either('run', 'version')}. `,
            'They are set aside, and each of those items is queued for review.',
          ),
          rowList(diff.edits_dropped),
        ]
      : null,
    diff.rewritten.length
      ? [
          h(
            'p',
            { class: 'label' },
            either(
              `${count(diff.rewritten.length, 'item reads', 'items read')} differently in the new run. The values below are the new ones.`,
              'These read differently in the new version. The tags below are the new ones.',
            ),
          ),
          h(
            'ul',
            { class: 'rows' },
            diff.rewritten.map((row) => h('li', { class: 'row' }, h('span', null, shortHeading(row.heading)), outcomeBadge(row.outcome, rowContext(row)), facetTags(row))),
          ),
        ]
      : null,
    diff.rulings_met.length
      ? [
          h('p', { class: 'label' }, either('You asked for these, and the miner has now included them. They no longer wait.', 'You asked for these, and they are in the set now.')),
          h('ul', { class: 'rows' }, diff.rulings_met.map((row) => h('li', { class: 'row' }, row.heading))),
        ]
      : null,
    gone.length
      ? [
          h('p', { class: 'label' }, either('Judged items that are no longer in the run. Their judgements are kept.', 'Judged examples that are no longer in the set. Your judgements are kept.')),
          rowList(gone),
        ]
      : null,
    dropped
      ? h(
          'p',
          { class: 'muted' },
          either(
            `${count(dropped, 'rule is', 'rules are')} removed because another rule already covers the same items.`,
            `${count(dropped, 'lesson is', 'lessons are')} removed because another lesson already covers the same examples.`,
          ),
        )
      : null,
  );
}

// A change the workbench suggested is shown before it is applied, and it is sent exactly as it was shown.
//   current    the suggestion was worked out on the dataset as it is now. Its own change is sent.
//   otherwise  the dataset moved on. A new change is built for the dataset as it is now, and Apply
//              waits for a preview of exactly that change.
// state.offers is emptied whenever the dataset moves, so an offer never outlives the dataset it was built on.
function offerOf(proposal) {
  let offer = state.offers.get(proposal.id);
  if (!offer) {
    const current = proposal.change.base === state.head.seq;
    const change = current ? proposal.change : { ...proposal.change, id: uuid(), base: state.head.seq };
    offer = { current, change, preview: slot() };
    state.offers.set(proposal.id, offer);
  }
  return offer;
}

function redraw() {
  render();
  renderPanel();
}

async function loadPreview(proposal, again = false) {
  const offer = offerOf(proposal);
  if (offer.preview.status !== 'idle' && !again) return;
  const pending = load(offer.preview, () => api.preview(offer.change));
  redraw();
  if (await pending) redraw();
}

function refusedNote(refused) {
  return h(
    'div',
    { class: 'warn' },
    h('p', null, 'As it stands this would be refused. ', refused.say),
    refused.reason === 'stale' ? h('button', { type: 'button', class: 'btn', onclick: catchUp }, 'Load the latest') : null,
  );
}

function previewBody(proposal) {
  const { preview } = offerOf(proposal);
  if (preview.status === 'idle') return null;
  return loadable(preview, {
    loading: 'Working out the exact change…',
    retry: () => loadPreview(proposal, true),
    ready: (diff) => (diff.refused ? [refusedNote(diff.refused), diffView(diff, `preview:${proposal.id}`)] : diffView(diff, `preview:${proposal.id}`)),
  });
}

// The earlier judgements a way out replaces, each with what it was and what it becomes.
function revisions(proposal, known) {
  const named = new Map([...known, ...proposal.revises.map((entry) => [entry.row.key, entry])]);
  return proposal.change.judgements
    .filter((judgement) => judgement.revises !== null)
    .map((judgement) => {
      const earlier = named.get(judgement.item);
      return { judgement, earlier: earlier && earlier.seq === judgement.revises ? earlier : null };
    });
}

function revisionRow({ judgement, earlier }) {
  if (!earlier) return h('li', { class: 'exception' }, h('p', { class: 'warn' }, 'An earlier judgement that this page cannot show.'));
  const { row } = earlier;
  const outcome = judgement.decision === 'in' ? 'Kept' : 'Left out';
  const edits = Object.entries(judgement.edits);
  return h(
    'li',
    { class: 'exception' },
    h('div', { class: 'row' }, opener(row.card, row.key, row.heading)),
    judgementWords(earlier.judged, earlier),
    h('p', null, h('strong', null, 'It becomes: '), edits.length ? `${outcome}, with ${editWords(edits)}` : outcome, '.'),
    judgement.text ? h('blockquote', null, judgement.text) : null,
  );
}

function proposalRow(proposal, holder, onApply, { label = 'Apply', known = new Map(), anchor = null } = {}) {
  const ticket = holder.ticket?.id === proposal.id ? holder.ticket : null;
  const offer = offerOf(proposal);
  const { preview } = offer;
  const checked = preview.status === 'ready' && !preview.data.refused;
  const replaced = revisions(proposal, known);
  const unnamed = replaced.some((entry) => !entry.earlier);
  const check = () => {
    state.open.add(`preview:${proposal.id}`);
    loadPreview(proposal, preview.status === 'error');
  };
  const waitingOnOther = isBusy() && !(ticket?.change && state.unsettled?.change === ticket.change);
  let button = { text: replaced.length ? `Replace ${count(replaced.length, 'judgement', 'judgements')}` : label, onclick: onApply, disabled: waitingOnOther || unnamed };
  if (ticket?.busy) button = { text: 'Applying…', disabled: true };
  else if (ticket?.change) button = { text: 'Try again', onclick: onApply, disabled: waitingOnOther };
  else if (!offer.current && !checked) {
    const refused = preview.data?.refused ?? null;
    const explain = () => openRefusal(refused, { proposal, anchor, exceptions: preview.data.exceptions });
    if (preview.status === 'loading') button = { text: 'Checking…', disabled: true };
    else if (preview.status !== 'ready') button = { text: 'Check again', onclick: check, disabled: false };
    else if (refused.ways_out.length) button = { text: 'See what you can do', onclick: explain, disabled: false };
    else button.disabled = true;
  }
  const facts = offer.current ? proposalFacts(proposal) : checked ? diffFacts(preview.data) : null;
  return h(
    'li',
    { class: 'rung' },
    h(
      'div',
      { class: 'rung-main' },
      h('p', { class: 'rung-say' }, readable(proposal.say)),
      facts
        ? h('ul', { class: 'facts' }, facts.map((fact) => h('li', null, fact)))
        : h(
            'p',
            { class: 'moved' },
            'The dataset changed after this was suggested. ',
            preview.status === 'ready' ? 'As it stands it would be refused.' : 'Check it again before you apply it.',
          ),
      replaced.length
        ? [
            h('p', { class: 'label' }, `This replaces ${count(replaced.length, 'earlier judgement', 'earlier judgements')}. The earlier one stays in the history.`),
            h('ul', { class: 'exceptions revisions' }, replaced.map(revisionRow)),
            unnamed ? h('p', { class: 'warn' }, 'This page cannot show every judgement this would replace, so it cannot be done from here.') : null,
          ]
        : null,
      disclosure(`preview:${proposal.id}`, 'Preview what changes', h('div', { class: 'preview' }, previewBody(proposal)), () => loadPreview(proposal)),
      ticket?.message
        ? h(
            'p',
            { class: 'error', role: 'alert' },
            ticket.change ? 'The workbench did not confirm this. ' : 'Not applied. ',
            ticket.message,
            ticket.change ? ' Try again sends the same change again.' : '',
          )
        : null,
    ),
    h(
      'button',
      { type: 'button', class: 'btn btn-primary', disabled: button.disabled, 'data-fid': `apply:${proposal.id}`, onclick: button.onclick },
      button.text,
    ),
  );
}

// Applies a suggested change. `holder.ticket` keeps the change while its answer is unknown, so
// "Try again" sends the very same change.
async function apply(proposal, holder, { anchor = null, done }) {
  const held = holder.ticket?.id === proposal.id ? holder.ticket.change : null;
  const change = held ?? offerOf(proposal).change;
  holder.ticket = { id: proposal.id, busy: true, message: '', change };
  const pending = send(change, () => apply(proposal, holder, { anchor, done }));
  redraw();
  const result = await pending;
  if (result.unknown) {
    holder.ticket = { id: proposal.id, busy: false, message: result.unknown, change };
    redraw();
    return;
  }
  if (result.rejected) {
    holder.ticket = { id: proposal.id, busy: false, message: result.rejected, change: null };
    redraw();
    return;
  }
  holder.ticket = null;
  if (result.refusal) {
    redraw();
    openRefusal(result.refusal, { proposal, anchor });
    return;
  }
  const status = await refresh();
  done(result.receipt, status);
  redraw();
  if (result.receipt.contests.length) openContest(result.receipt.contests, { anchor, saved: true });
}

// Sends one change for a button. `holder.pending` keeps the change while its answer is unknown.
async function act(holder, build, done) {
  const change = holder.pending ?? build();
  Object.assign(holder, { busy: true, message: '', pending: null });
  const pending = send(change, () => act(holder, () => change, done));
  redraw();
  const result = await pending;
  holder.busy = false;
  if (result.receipt) {
    const status = await refresh();
    done(result.receipt, change, status);
    redraw();
    return;
  }
  if (result.unknown) Object.assign(holder, { pending: change, message: result.unknown });
  if (result.rejected) holder.message = result.rejected;
  redraw();
  if (result.refusal) openRefusal(result.refusal);
}

function handoffLine(status) {
  if (!status || status.unknown) return 'The workbench could not confirm that the hand-off for the miner was written.';
  if (status.problems.length) return `It is saved, but the hand-off for the miner was not written. ${status.problems.map(sentence).join(' ')}`;
  return 'It is written to the hand-off for the miner.';
}

function handoffNote(status, promised) {
  if (STUDIO) return null;
  if (status?.problems.length) {
    return h(
      'p',
      { class: 'warn', role: 'alert' },
      'It is saved, but the hand-off for the miner may not be up to date. The workbench reported: ',
      status.problems.map(sentence).join(' '),
    );
  }
  if (!promised) return null;
  if (!status || status.unknown) {
    return h('p', { class: 'warn' }, 'The workbench could not confirm that the hand-off for the miner was written. The Policy screen shows the hand-off.');
  }
  return h('p', { class: 'muted' }, 'It is written to the hand-off for the miner.');
}

// ---- judging a card

function callWords(part) {
  if (part.mined.decision === 'out') return { in: 'Should be in', out: 'Agree, leave it out' };
  if (part.kind === 'case') return { in: 'Keep example', out: 'Leave example out' };
  return { in: 'Keep in set', out: 'Leave out' };
}

const chipId = (chip) => JSON.stringify(chip.term);
const minedValue = (part, name) => part.chips.find((chip) => chip.term.facet === name)?.term.values[0] ?? null;

// A correction picked in a box that the set does not have yet.
function pendingEdits(part) {
  const draft = state.drafts.get(part.key);
  if (!draft) return [];
  return Object.entries(draft.edits).filter(([name, value]) => name in part.editable && value !== part.fields[name]);
}

function editsFor(part) {
  const edits = dict(part.outcome.edits);
  for (const [name, value] of pendingEdits(part)) {
    if (value === minedValue(part, name)) delete edits[name];
    else edits[name] = value;
  }
  return edits;
}

function judgementFor(part, decision) {
  const draft = draftOf(part.key);
  return {
    item: part.key,
    decision,
    edits: decision === 'in' ? editsFor(part) : {},
    reasons: part.chips.filter((chip) => draft.reasons.has(chipId(chip)) && correctedTo(chip, part) === null).map((chip) => chip.term),
    text: draft.text,
    revises: part.judged ? part.judged.seq : null,
  };
}

function keepExampleJudgements(card) {
  return card.parts
    .filter((part) => part.kind === 'case' || (part.kind === 'claim' && part.outcome.decision === 'in'))
    .filter((part) => part.judged?.judgement.decision !== 'in')
    .map((part) => judgementFor(part, 'in'));
}

// Always built from the card and the boxes as they are now, never kept from an earlier moment.
function judgementsFor(card, part, decision) {
  if (STUDIO) return studioJudgements(card, part, decision);
  return part.kind === 'case' && decision === 'in' ? keepExampleJudgements(card) : [judgementFor(part, decision)];
}

// Corrections that would be saved with a call without having just been picked for it.
function carried(card, part, judgements, edited) {
  return judgements
    .filter((judgement) => !(edited && judgement.item === part.key))
    .map((judgement) => card.parts.find((other) => other.key === judgement.item))
    .map((other) => ({ part: other, edits: pendingEdits(other) }))
    .filter((entry) => entry.edits.length);
}

function newCallWords(part, judgements) {
  const names = callWords(part);
  const claims = STUDIO ? 0 : judgements.filter((judgement) => judgement.item !== part.key).length;
  if (claims) return `${names.in}, with the ${count(claims, 'claim', 'claims')} now in it`;
  const { decision, edits } = judgements.find((judgement) => judgement.item === part.key) ?? judgements[0];
  const corrections = Object.entries(edits);
  return decision === 'in' && corrections.length ? `${names.in}, with ${editWords(corrections)}` : names[decision];
}

function ask(card, part, decision, { edited = false } = {}) {
  const judgements = judgementsFor(card, part, decision);
  if (!judgements.length) return;
  const revising = judgements.some((judgement) => judgement.revises !== null);
  if (!revising && !carried(card, part, judgements, edited).length) {
    save(part.key, judgements);
    return;
  }
  state.flows.set(part.key, { phase: 'confirm', decision, edited, moved: false });
  render();
  focusFid(`${hostId()}:confirm:${part.key}`);
}

function save(anchor, judgements) {
  const sent = new Map(judgements.map((judgement) => [judgement.item, draftKey(draftOf(judgement.item))]));
  return submit(anchor, newChange({ judgements }), sent);
}

// `sent` remembers what each box held when the change was built. A box is emptied after the save
// only when it still holds exactly that.
async function submit(anchor, change, sent) {
  const mark = focusMark();
  const host = hostId();
  state.flows.set(anchor, { phase: 'saving', items: new Set(sent.keys()) });
  const pending = send(change, () => submit(anchor, change, sent));
  redraw();
  const result = await pending;
  if (result.unknown) {
    state.flows.set(anchor, { phase: 'unknown', change, sent, message: result.unknown });
    redraw();
    settleFocus(mark, `${host}:retry:${anchor}`);
    return;
  }
  if (!result.receipt) {
    state.flows.set(anchor, { phase: 'unsaved', message: result.refusal ? result.refusal.say : result.rejected });
    redraw();
    if (result.refusal) openRefusal(result.refusal, { anchor });
    else settleFocus(mark, `${host}:unsaved:${anchor}`);
    return;
  }
  const { receipt } = result;
  const handoff = await refresh();
  let leftover = false;
  for (const [item, key] of sent) {
    const draft = state.drafts.get(item);
    if (!draft) continue;
    if (draftKey(draft) === key) state.drafts.delete(item);
    else leftover = true;
  }
  state.flows.set(anchor, { phase: 'saved', receipt, ticket: null, applied: null, leftover, handoff });
  redraw();
  settleFocus(mark, `${host}:after:${anchor}`);
  if (receipt.contests.length) openContest(receipt.contests, { anchor, saved: true });
}

async function applyRung(anchor, proposal) {
  const flow = state.flows.get(anchor);
  const mark = focusMark();
  const host = hostId();
  const done = (receipt, handoff) => {
    flow.applied = { say: proposal.say, receipt, handoff };
  };
  await apply(proposal, flow, { anchor, done });
  settleFocus(mark, `${host}:after:${anchor}`);
}

function sendingItems() {
  const items = new Set();
  for (const flow of state.flows.values()) {
    if (flow.phase === 'saving') for (const item of flow.items) items.add(item);
  }
  return items;
}

// On a studio project the expert can correct a tag. The engine still holds the value the example was written
// with, and only that value can be a reason. So a corrected tag is shown with its new value and is not a
// reason to pick: this is that new value, or null.
const correctedTo = (chip, part) => (STUDIO ? StudioKit.correctedTo(chip, part.fields, state.drafts.get(part.key)?.edits ?? NONE) : null);

function chipButton(chip, part, draft, fid, disabled) {
  const now = correctedTo(chip, part);
  if (now !== null) {
    return h(
      'span',
      { class: 'chip chip-corrected' },
      `${facetLabel(chip.term.facet)} is ${now}`,
      h('span', { class: 'tag-was' }, `, corrected from ${chip.term.values[0]}`),
    );
  }
  const id = chipId(chip);
  const button = h('button', { type: 'button', class: 'chip', 'aria-pressed': String(draft.reasons.has(id)), disabled, 'data-fid': fid }, readable(chip.say));
  button.addEventListener('click', () => {
    if (draft.reasons.has(id)) draft.reasons.delete(id);
    else draft.reasons.add(id);
    button.setAttribute('aria-pressed', String(draft.reasons.has(id)));
  });
  return button;
}

function fieldEditors(card, part, host, off) {
  const names = Object.keys(part.editable);
  if (!names.length) return null;
  const draft = draftOf(part.key);
  const pending = new Map(pendingEdits(part));
  return h(
    'div',
    { class: 'fields', role: 'group', 'aria-label': 'Keep it with a correction' },
    h('span', { class: 'fields-label' }, 'or keep it with a correction'),
    names.map((name) => {
      const inSet = part.fields[name] ?? '';
      const current = pending.get(name) ?? inSet;
      const options = [...part.editable[name]];
      for (const value of [inSet, current]) if (!options.includes(value)) options.unshift(value);
      const onchange = (value) => {
        const edits = dict(draft.edits);
        if (value === inSet) delete edits[name];
        else edits[name] = value;
        draft.edits = edits;
        if (pendingEdits(part).length) {
          ask(card, part, 'in', { edited: true });
          return;
        }
        const flow = state.flows.get(part.key);
        if (flow?.phase === 'confirm' && flow.edited) state.flows.delete(part.key);
        render();
      };
      const attrs = { disabled: off, 'data-fid': `${host.id}:field-${name}:${part.key}` };
      return field(title(facetLabel(name)), choose(options.map((value) => [value, value]), current, onchange, attrs));
    }),
  );
}

function includeHint(part) {
  if (part.can_include) return null;
  if (STUDIO) return 'This cannot go into the set as it is. If you say it should be in, it waits for the next version.';
  if (part.kind === 'draft') return 'The miner has no label for this. If you say it should be in, it waits for the next mining run.';
  if (part.mined.decision === 'in') return 'The workbench could not rebuild this from the run. If you keep it, it waits for the next mining run.';
  if (part.kind === 'case') {
    return 'The miner rejected this example. If you say it should be in, it waits for the next mining run, and your words go to the miner with it.';
  }
  return 'This claim is on an example the miner rejected. If you say it should be in, it waits for the next mining run.';
}

function callBar(card, part, host, { off, saving }) {
  const says = callWords(part);
  const current = part.judged?.judgement.decision ?? null;
  const example = part.kind === 'case';
  const minedIn = part.mined.decision === 'in';
  const emptied = example && minedIn && part.outcome.by === 'empty';
  const kept = example && keepExampleJudgements(card).length === 0;
  const hint = includeHint(part);
  const button = (decision, label, disabled) =>
    h(
      'button',
      {
        type: 'button',
        class: `btn call call-${decision}`,
        'aria-pressed': String(current === decision),
        disabled: off || disabled,
        'data-fid': `${host.id}:call-${decision}:${part.key}`,
        onclick: () => ask(card, part, decision),
      },
      label,
    );
  return h(
    'div',
    { class: 'call-bar' },
    button('in', kept && minedIn ? 'Example kept' : says.in, kept || emptied),
    button('out', says.out, false),
    saving ? h('span', { class: 'saving', role: 'status' }, 'Saving…') : null,
    fieldEditors(card, part, host, off),
    pendingEdits(part).map(([name, value]) =>
      h('p', { class: 'hint unsaved' }, `${title(facetLabel(name))} is set to ${value} here. That is not saved. The set has ${part.fields[name]}.`),
    ),
    emptied
      ? h('p', { class: 'hint' }, 'Every part of its answer is left out, so the example is out. Keep one part to bring it back.')
      : null,
    hint ? h('p', { class: 'hint' }, hint) : null,
  );
}

function confirmBar(card, part, flow, host, off) {
  const judgements = judgementsFor(card, part, flow.decision);
  const cancel = () => {
    state.flows.delete(part.key);
    if (flow.edited) draftOf(part.key).edits = dict();
    render();
    focusFid(`${host.id}:call-${flow.decision}:${part.key}`);
  };
  const moved = flow.moved
    ? h('p', { class: 'moved' }, 'The dataset changed after you asked for this. This is the call as it stands now.')
    : null;
  if (!judgements.length) {
    return h(
      'div',
      { class: 'confirm', role: 'group', 'aria-label': 'Save this call' },
      moved,
      h('p', null, 'Nothing is left to save for this call.'),
      h('button', { type: 'button', class: 'btn', 'data-fid': `${host.id}:confirm:${part.key}`, onclick: cancel }, 'Close'),
    );
  }
  const revising = judgements.some((judgement) => judgement.revises !== null);
  return h(
    'div',
    { class: 'confirm', role: 'group', 'aria-label': revising ? 'Replace the earlier judgement' : 'Save this call' },
    moved,
    h(
      'p',
      null,
      h('strong', null, `New call: ${newCallWords(part, judgements)}.`),
      revising ? ' This replaces the earlier judgement. The earlier one stays in the history.' : '',
    ),
    carried(card, part, judgements, flow.edited).map((entry) =>
      entry.part.key === part.key
        ? h('p', null, 'You chose this correction earlier and it is not saved yet. This saves it.')
        : h('p', null, `This also saves your correction on ${entry.part.view.heading}: ${editWords(entry.edits)}.`),
    ),
    h(
      'button',
      {
        type: 'button',
        class: 'btn btn-primary',
        disabled: off,
        'data-fid': `${host.id}:confirm:${part.key}`,
        onclick: () => save(part.key, judgementsFor(card, part, flow.decision)),
      },
      revising ? 'Yes, replace it' : 'Yes, save it',
    ),
    h('button', { type: 'button', class: 'btn', onclick: cancel }, 'Cancel'),
  );
}

function unknownNote(part, flow, host) {
  return h(
    'div',
    { class: 'error', role: 'alert' },
    h('p', null, 'The workbench did not confirm this call. ', flow.message),
    h(
      'p',
      null,
      'Try again sends the same call again, exactly as you first made it. Anything you have changed since stays in its box and is not sent.',
    ),
    h(
      'button',
      {
        type: 'button',
        class: 'btn',
        disabled: sending > 0,
        'data-fid': `${host.id}:retry:${part.key}`,
        onclick: () => submit(part.key, flow.change, flow.sent),
      },
      'Try again',
    ),
  );
}

function unsavedNote(part, flow, host) {
  const dismiss = () => {
    state.flows.delete(part.key);
    render();
  };
  return h(
    'div',
    { class: 'error', role: 'alert', tabindex: '-1', 'data-fid': `${host.id}:unsaved:${part.key}` },
    h('p', null, 'Not saved. ', flow.message, ' What you typed is still here.'),
    h('button', { type: 'button', class: 'btn', onclick: dismiss }, 'Dismiss'),
  );
}

function controls(card, part, host) {
  const flow = state.flows.get(part.key) ?? { phase: 'idle' };
  const draft = draftOf(part.key);
  const locked = sendingItems().has(part.key);
  const off = host.stale || host.loading || isBusy();
  const why = h('textarea', {
    class: 'why',
    rows: String(Math.min(6, draft.text.split('\n').length)),
    placeholder: 'Why? Your own words help suggest what else to change.',
    'aria-label': `Why, for ${shortHeading(part.view.heading)}`,
    disabled: locked,
    'data-fid': `${host.id}:why:${part.key}`,
    oninput: (event) => {
      draft.text = event.target.value;
    },
  });
  why.value = draft.text;
  return h(
    'div',
    { class: 'controls' },
    part.chips.length
      ? h(
          'div',
          { class: 'chips', role: 'group', 'aria-label': 'Reasons' },
          h('span', { class: 'chips-label' }, 'Because'),
          part.chips.map((chip, index) => chipButton(chip, part, draft, `${host.id}:chip-${index}:${part.key}`, locked)),
          part.chips.some((chip) => correctedTo(chip, part) !== null) ? h('span', { class: 'chips-hint muted' }, 'A tag you corrected is not offered as a reason.') : null,
        )
      : null,
    // On a studio project the expert says why in the instruction box of the stream.
    STUDIO ? null : why,
    flow.phase === 'confirm' ? confirmBar(card, part, flow, host, off) : callBar(card, part, host, { off, saving: flow.phase === 'saving' }),
    flow.phase === 'unknown' ? unknownNote(part, flow, host) : null,
    flow.phase === 'unsaved' ? unsavedNote(part, flow, host) : null,
  );
}

function afterBlock(part, host) {
  const flow = state.flows.get(part.key);
  if (flow?.phase !== 'saved') return null;
  const { receipt, applied } = flow;
  const attrs = { class: 'after', tabindex: '-1', 'data-fid': `${host.id}:after:${part.key}` };
  const dismiss = () => {
    state.flows.delete(part.key);
    render();
  };
  const close = h('button', { type: 'button', class: 'btn btn-quiet', onclick: dismiss }, 'Dismiss');
  if (applied) {
    return h(
      'div',
      attrs,
      h('p', { class: 'after-title' }, glyph('✓'), `Applied. ${sentence(applied.say)}`),
      h('p', null, `This is ${either('dataset v', 'version ')}${applied.receipt.version}.`),
      diffChanges(applied.receipt.diff, `applied:${part.key}`),
      handoffNote(applied.handoff, false),
      close,
    );
  }
  const rungs = receipt.suggestions;
  const waiting = part.outcome.waiting;
  const still = !splitFlips(receipt.diff).changed.length && !rungs.length && !waiting;
  return h(
    'div',
    attrs,
    h('p', { class: 'after-title' }, glyph('✓'), rungs.length ? either('Saved. Apply this to similar items?', 'Saved. Apply this to similar examples?') : 'Saved.'),
    flow.leftover
      ? h('p', { class: 'warn' }, 'It is saved as you first sent it. What you changed after that is still in its box and is not saved.')
      : null,
    listedFlips(receipt.diff.flips).length > 1 ? diffChanges(receipt.diff, `saved:${part.key}`) : null,
    waiting ? h('p', { class: 'muted' }, either('It waits for the miner. It can ship after the next mining run.', 'It waits for the next version.')) : null,
    still ? h('p', { class: 'muted' }, 'The set itself did not change.') : null,
    handoffNote(flow.handoff, waiting),
    rungs.length
      ? h(
          'ol',
          { class: 'ladder' },
          h(
            'li',
            { class: 'rung rung-done' },
            h(
              'div',
              { class: 'rung-main' },
              h('p', { class: 'rung-say' }, 'Just this one'),
              h('p', { class: 'muted' }, 'Done. Nothing more to click.'),
            ),
          ),
          rungs.map((proposal) => proposalRow(proposal, flow, () => applyRung(part.key, proposal), { anchor: part.key })),
        )
      : null,
    close,
  );
}

// The texts are what the miner wrote. A saved correction replaces the value it corrects and says so.
function texts(map, edits = NONE) {
  return Object.entries(map).map(([label, text]) => {
    const corrected = label in edits && String(edits[label]) !== String(text);
    const body = corrected
      ? h('p', { class: 'body' }, String(edits[label]), h('span', { class: 'tag-was' }, `, corrected from ${text}`))
      : h('p', { class: 'body' }, text);
    return h('div', { class: 'text' }, h('p', { class: 'label' }, title(words(label))), body);
  });
}

function remark(entry) {
  const where = [entry.unit, entry.anchor].filter(Boolean).join(' · ');
  return h(
    'li',
    { class: 'remark' },
    h(
      'p',
      { class: 'remark-head' },
      h('strong', null, entry.actor),
      STUDIO ? null : h('span', { class: `actor actor-${entry.actor_kind}` }, ACTOR[entry.actor_kind] ?? entry.actor_kind),
      STUDIO ? null : timeEl(entry.at),
      where ? h('span', { class: 'muted' }, where) : null,
      entry.url ? link(entry.url, 'Open') : null,
    ),
    h('p', { class: 'body' }, entry.body),
    entry.hunk ? h('pre', { class: 'hunk' }, entry.hunk) : null,
  );
}

function evidence(part) {
  const { thread, links } = part.view;
  return [
    thread.length
      ? disclosure(
          `thread:${part.key}`,
          either(`Evidence thread (${count(thread.length, 'remark', 'remarks')})`, `Material used (${count(thread.length, 'passage', 'passages')})`),
          h('ol', { class: 'thread' }, thread.map(remark)),
        )
      : null,
    links.length ? h('ul', { class: 'links' }, links.map((url) => h('li', null, link(url)))) : null,
  ];
}

function partView(card, part, host) {
  const focused = host.focus === part.key ? ' part-focus' : '';
  return h(
    'section',
    { class: `part part-${part.kind}${focused}`, 'aria-label': `${title(KIND[part.kind][0])}: ${part.view.heading}` },
    h('div', { class: 'part-head' }, h('h4', null, part.view.heading), outcomeBadge(part.outcome, partContext(part))),
    ruleNote(part.outcome),
    texts(part.view.texts, part.outcome.edits),
    evidence(part),
    part.judged ? judgementWords(part.judged.judgement, part.judged, part.mined.decision === 'out' ? VERDICT.candidate : VERDICT.kept) : null,
    controls(card, part, host),
    afterBlock(part, host),
  );
}

function answerGroup(card, example, claims, host) {
  if (claims.length) {
    return h(
      'section',
      { class: 'group' },
      h('h3', { class: 'group-title' }, `Reference answer (${count(claims.length, 'claim', 'claims')})`),
      claims.map((part) => partView(card, part, host)),
    );
  }
  if (!example) return null;
  return h(
    'section',
    { class: 'group' },
    h('h3', { class: 'group-title' }, 'Reference answer'),
    h(
      'p',
      { class: 'control-note' },
      example.mined.decision === 'in'
        ? 'Control example. Its reference answer is empty on purpose.'
        : 'The miner found nothing it could put in a reference answer.',
    ),
  );
}

// host: { id, focus, stale, loading, reload }. A stale card could not be read again after the last
// change, so nothing on it can be judged until it reloads.
function staleNote(host) {
  if (!host.stale) return null;
  return h(
    'div',
    { class: 'warn', role: 'alert' },
    h('p', null, 'This example could not be reloaded after the last change. It may be out of date, so its buttons are off until it reloads.'),
    h('button', { type: 'button', class: 'btn', 'data-fid': `${host.id}:reload`, onclick: host.reload }, 'Reload this example'),
  );
}

function cardView(card, host) {
  if (STUDIO) return studioCard(card, host);
  const example = card.parts.find((part) => part.kind === 'case') ?? null;
  const claims = card.parts.filter((part) => part.kind === 'claim');
  const drafts = card.parts.filter((part) => part.kind === 'draft');
  const input = card.input ?? example?.view.input ?? null;
  return h(
    'article',
    { class: 'card', 'aria-labelledby': `${host.id}-title` },
    staleNote(host),
    h(
      'header',
      { class: 'card-head' },
      h('p', { class: 'card-why' }, h('span', { class: 'lane' }, LANE[card.lane] ?? card.lane), card.why),
      h(
        'div',
        { class: 'card-title' },
        h('h2', { id: `${host.id}-title`, tabindex: '-1' }, card.title),
        card.url ? link(card.url, 'Open the source') : null,
      ),
      example ? [outcomeBadge(example.outcome, partContext(example)), ruleNote(example.outcome)] : null,
    ),
    input ? disclosure(`input:${card.key}`, 'What the evaluated model is given', h('pre', { class: 'input-text' }, input)) : null,
    answerGroup(card, example, claims, host),
    drafts.length
      ? h(
          'section',
          { class: 'group' },
          h('h3', { class: 'group-title' }, `Left out by the miner (${drafts.length})`),
          drafts.map((part) => partView(card, part, host)),
        )
      : null,
    example
      ? h(
          'section',
          { class: 'example-bar', 'aria-label': 'The whole example' },
          h('h3', { class: 'group-title' }, 'The whole example'),
          texts(example.view.texts, example.outcome.edits),
          example.judged
            ? judgementWords(example.judged.judgement, example.judged, example.mined.decision === 'out' ? VERDICT.candidate : VERDICT.kept)
            : null,
          controls(card, example, host),
          afterBlock(example, host),
        )
      : null,
  );
}

// ---- panel: refusals and contests

function openLayer(dialog) {
  if (dialog.open) return;
  dialog.showModal();
  layers.push(dialog);
}

const byKey = (entries) => new Map(entries.map((entry) => [entry.row.key, entry]));
const OUT_OF_DATE = ['stale', 'revision', 'unknown_item'];

function headingOf(key) {
  const cards = [...(state.review.batch.data?.cards ?? []), state.drawer?.card.data].filter(Boolean);
  for (const card of cards) {
    const part = card.parts.find((entry) => entry.key === key);
    if (part) return part.view.heading;
  }
  const row = state.items.page.data?.rows.find((entry) => entry.key === key);
  return row ? row.heading : `${title((KIND[kindOf(key)] ?? ['item'])[0])} in this ${either('run', 'set')}`;
}

function openRefusal(refusal, { proposal = null, anchor = null, exceptions = [] } = {}) {
  const fromWays = refusal.ways_out.flatMap((way) => [...way.exceptions, ...way.revises]);
  const known = byKey([...(proposal?.exceptions ?? []), ...exceptions, ...fromWays]);
  showPanel({
    title: REFUSAL_TITLE[refusal.reason] ?? 'This change was not applied',
    say: readable(refusal.say),
    note: '',
    stale: OUT_OF_DATE.includes(refusal.reason),
    exceptions: refusal.items.filter((key) => known.has(key)).map((key) => known.get(key)),
    loose: refusal.items.filter((key) => !known.has(key)),
    known,
    waysOut: refusal.ways_out,
    anchor,
    close: 'Close',
  });
}

function openContest([contest, ...rest], { anchor = null, saved = false } = {}) {
  const more = either(
    count(rest.length, 'more rule disagrees too. It comes', 'more rules disagree too. They come'),
    count(rest.length, 'more lesson disagrees too. It comes', 'more lessons disagree too. They come'),
  );
  const next = rest.length ? ` ${more} up next.` : '';
  const rule = either('rule', 'lesson');
  showPanel({
    title: saved ? `Saved. A ${rule} now disagrees with your judgements` : `A ${rule} disagrees with your judgements`,
    say: readable(contest.say),
    note: `${count(contest.confirms, 'earlier judgement agrees', 'earlier judgements agree')} with the ${rule}. Until you settle this, the set cannot be exported.${next}`,
    stale: false,
    exceptions: contest.exceptions,
    loose: [],
    known: byKey([...contest.exceptions, ...contest.ways_out.flatMap((way) => way.revises)]),
    waysOut: contest.ways_out,
    anchor,
    close: 'Decide later',
  });
}

function showPanel(spec) {
  state.panel = { ...spec, ticket: null };
  renderPanel();
  openLayer(els.panel);
}

function takeWayOut(proposal) {
  const panel = state.panel;
  const done = (receipt, handoff) => {
    const flow = state.flows.get(panel.anchor);
    if (flow?.phase === 'saved') flow.applied = { say: proposal.say, receipt, handoff };
    if (state.panel === panel) els.panel.close();
    toast(`Done. ${sentence(proposal.say)} ${setWords(receipt.diff)}`);
  };
  apply(proposal, panel, { anchor: panel.anchor, done });
}

function renderPanel() {
  const panel = state.panel;
  if (!panel) return;
  const involved = panel.exceptions.length || panel.loose.length;
  const latest = () => {
    els.panel.close();
    catchUp();
  };
  keepFocus(() =>
    fill(
      els.panel,
      h(
        'div',
        { class: 'panel-inner' },
        h('h2', { id: 'panel-title' }, panel.title),
        h('p', { class: 'panel-say' }, panel.say),
        panel.note ? h('p', { class: 'muted' }, panel.note) : null,
        involved
          ? h(
              'section',
              null,
              h('h3', null, panel.exceptions.length ? 'The judgements that disagree' : either('The items involved', 'The examples involved')),
              h(
                'ul',
                { class: 'exceptions' },
                panel.exceptions.map(exceptionRow),
                panel.loose.map((key) => h('li', { class: 'row' }, opener(key, key, headingOf(key)))),
              ),
            )
          : null,
        panel.waysOut.length
          ? h(
              'section',
              null,
              h('h3', null, 'What you can do'),
              h(
                'ol',
                { class: 'ladder' },
                panel.waysOut.map((way) => proposalRow(way, panel, () => takeWayOut(way), { label: 'Do this', known: panel.known })),
              ),
            )
          : null,
        h(
          'div',
          { class: 'panel-foot' },
          panel.stale
            ? h('button', { type: 'button', class: 'btn btn-primary', 'data-fid': 'panel:latest', onclick: latest }, 'Load the latest')
            : h('button', { type: 'button', class: 'btn', 'data-fid': 'panel:close', onclick: () => els.panel.close() }, panel.close),
        ),
      ),
    ),
  );
}

// ---- drawer

function openDrawer(key, focus = key) {
  const from = els.drawer.open ? state.drawer.from : (document.activeElement?.dataset?.fid ?? null);
  state.drawer = { key, focus, card: slot(), from };
  openLayer(els.drawer);
  loadDrawer();
}

async function loadDrawer() {
  const drawer = state.drawer;
  const pending = load(drawer.card, () => api.card(drawer.key));
  renderDrawer();
  await pending;
  if (state.drawer !== drawer) return;
  keepFocus(renderDrawer);
  els.drawer.querySelector('.part-focus')?.scrollIntoView({ block: 'start' });
}

function renderDrawer() {
  const drawer = state.drawer;
  if (!drawer) return;
  const { status } = drawer.card;
  fill(
    els.drawer,
    h(
      'div',
      { class: 'drawer-inner' },
      h(
        'div',
        { class: 'drawer-bar' },
        h('button', { type: 'button', class: 'btn', 'data-fid': 'drawer:close', onclick: () => els.drawer.close() }, 'Close'),
      ),
      drawer.card.data
        ? cardView(drawer.card.data, { id: 'drawer', focus: drawer.focus, stale: status === 'error', loading: status === 'loading', reload: loadDrawer })
        : loadable(drawer.card, { loading: 'Opening the item…', retry: loadDrawer, ready: () => null }),
    ),
  );
}

// ---- header and banner

function trustMeter(health) {
  const bar = h(
    'div',
    { class: 'meter', role: 'img', 'aria-label': `Trust is ${percent(health.trust)}. The target is ${percent(health.target)}.` },
    h('div', { class: 'meter-fill' }),
    h('div', { class: 'meter-tick' }),
  );
  bar.style.setProperty('--fill', `${Math.min(1, health.trust) * 100}%`);
  bar.style.setProperty('--tick', `${health.target * 100}%`);
  return h(
    'div',
    { class: `trust${health.ready ? ' trust-ready' : ''}` },
    h('span', { class: 'trust-label' }, 'Trust'),
    bar,
    h('strong', { class: 'trust-number' }, percent(health.trust)),
    readinessPill(health),
  );
}

function readinessPill(health) {
  const toPolicy = (extra, ...children) => h('button', { type: 'button', class: `pill ${extra}`, onclick: () => showTab('policy') }, children);
  if (health.ready) return toPolicy('pill-ready', glyph('✓'), 'Ready to export');
  const contested = either(count(health.contested, 'rule needs', 'rules need'), count(health.contested, 'lesson needs', 'lessons need'));
  if (health.contested) return toPolicy('pill-blocked', glyph('!'), `${contested} your decision`);
  if (health.trust < health.target) return h('span', { class: 'pill' }, `Not ready yet. The target is ${percent(health.target)}`);
  return toPolicy('', 'Not ready yet. See Policy');
}

function header() {
  const nav = h(
    'nav',
    { class: 'tabs', 'aria-label': 'Screens' },
    Object.entries(TABS).map(([tab, label]) =>
      h(
        'button',
        {
          type: 'button',
          class: 'tab',
          'aria-current': state.tab === tab ? 'page' : null,
          'data-fid': `tab:${tab}`,
          onclick: () => showTab(tab),
        },
        label,
      ),
    ),
  );
  const head = state.head;
  if (!head) return [h('div', { class: 'top-row' }, h('strong', { class: 'run-name' }, either('Eval workbench', 'Eval studio'))), nav];
  const { health } = head;
  return [
    h(
      'div',
      { class: 'top-row' },
      STUDIO
        ? h('div', { class: 'run' }, h('a', { class: 'home-link', href: '/' }, 'All eval sets'), h('strong', { class: 'run-name' }, state.studio.view?.project.name ?? ''))
        : h('div', { class: 'run' }, h('strong', { class: 'run-name', title: head.run }, head.run.split('/').filter(Boolean).pop() ?? head.run), h('span', { class: 'muted' }, head.spec_name)),
      h('div', { class: 'version' }, `${either('Dataset v', 'Version ')}${head.version}`),
      trustMeter(health),
      h(
        'div',
        { class: 'counts' },
        either(`${count(health.cases_in, 'example', 'examples')} and ${count(health.claims_in, 'claim', 'claims')} in the set`, `${count(health.cases_in, 'example', 'examples')} in the set`),
        health.waiting ? either(`, ${health.waiting} waiting for the miner`, `, ${health.waiting} waiting for the next version`) : '',
      ),
      h('div', { class: 'who' }, h('span', { class: 'muted' }, 'Reviewer '), head.reviewer),
    ),
    nav,
  ];
}

// The page sends one change at a time. While the answer to one is unknown, nothing else is sent.
function unsettledStrip() {
  const { unsettled } = state;
  if (!unsettled) return null;
  return h(
    'section',
    { class: 'warn unsettled', role: 'alert' },
    h(
      'p',
      null,
      h('strong', null, 'Your last change is not confirmed. '),
      'The workbench did not answer, so the page cannot tell whether it was saved. Nothing else can be changed until this is settled. ',
      'Try again sends the same change again, and it is never saved twice.',
    ),
    h(
      'button',
      { type: 'button', class: 'btn btn-primary', disabled: sending > 0, 'data-fid': 'unsettled:retry', onclick: unsettled.again },
      sending > 0 ? 'Trying…' : 'Try again',
    ),
  );
}

function holderButton(holder, { label, busy, fid, onclick, extra = '', disabled = false }) {
  const off = holder.busy || (holder.pending ? sending > 0 : disabled || isBusy());
  return h(
    'button',
    { type: 'button', class: `btn ${extra}`, disabled: off, 'data-fid': fid, onclick },
    holder.busy ? busy : holder.pending ? 'Try again' : label,
  );
}

function holderNote(holder, failed) {
  if (!holder.message) return null;
  return h(
    'p',
    { class: 'error', role: 'alert' },
    holder.pending ? 'The workbench did not confirm this. ' : `${failed} `,
    holder.message,
    holder.pending ? ' Try again sends the same change again.' : '',
  );
}

function rebaseBanner(diff) {
  const rebase = state.rebase;
  const done = () => {
    toast('Your judgements and rules now sit on the new run.');
    state.review.passed.clear();
    boot();
  };
  return h(
    'section',
    { class: 'rebase', 'aria-labelledby': 'rebase-title' },
    h('h2', { id: 'rebase-title' }, 'The run was mined again since your last session'),
    h('p', null, 'Your judgements and rules are kept. Apply moves them onto the new run. This is what changes.'),
    diffView(diff, 'rebase'),
    diffIsQuiet(diff) && !diff.refused
      ? h('p', { class: 'muted' }, 'No item in the set changes. Apply still moves your judgements and rules onto the new run.')
      : null,
    diff.refused ? h('p', { class: 'warn' }, diff.refused.say) : null,
    diffIsQuiet(diff) ? null : h('p', { class: 'muted' }, 'A card opened from this list still shows the old run. It shows the new text after you apply.'),
    diff.rebase || diff.refused ? null : h('p', { class: 'warn' }, 'The workbench did not say which run to move to. Reload the page.'),
    holderButton(rebase, {
      label: 'Apply',
      busy: 'Applying…',
      fid: 'rebase',
      extra: 'btn-primary',
      disabled: !diff.rebase || Boolean(diff.refused),
      onclick: () => act(rebase, () => newChange({ rebase: diff.rebase }), done),
    }),
    holderNote(rebase, 'Not applied.'),
  );
}

// ---- review

function progress(card) {
  const needed = card.parts.filter((part) => part.kind !== 'draft' || card.lane === 'leftout' || card.parts.length === 1);
  const settled = (part) => Boolean(part.judged) || part.outcome.by === 'empty';
  return { done: needed.filter(settled).length, total: needed.length };
}

function railItem(card, index, current) {
  const { done, total } = progress(card);
  const finished = total > 0 && done === total;
  const stale = state.review.stale.has(card.key);
  return h(
    'li',
    null,
    h(
      'button',
      {
        type: 'button',
        class: `rail-card${finished ? ' rail-done' : ''}`,
        'aria-current': current ? 'true' : null,
        'data-fid': `rail:${index}`,
        onclick: () => openCard(index),
      },
      h('span', { class: 'rail-title' }, card.title),
      h('span', { class: 'rail-lane' }, laneWords(card).lane),
      h('span', { class: 'rail-state' }, stale ? 'Out of date' : finished ? [glyph('✓'), 'Done'] : either(`${done} of ${total} judged`, 'To judge')),
    ),
  );
}

function reviewScreen() {
  return reviewCards();
}

function reviewCards() {
  const { batch } = state.review;
  return loadable(batch, {
    loading: 'Choosing the next five…',
    retry: loadBatch,
    ready: (data) => {
      if (!data.cards.length) {
        return h(
          'div',
          { class: 'empty' },
          h('h2', null, 'Nothing is waiting for review'),
          h('p', null, 'You have judged every example the workbench would show you. The export is on the Policy screen.'),
          h('button', { type: 'button', class: 'btn', onclick: () => showTab('policy') }, 'Go to Policy'),
        );
      }
      const open = Math.min(state.review.open, data.cards.length - 1);
      const card = data.cards[open];
      const loading = batch.status === 'loading';
      return h(
        'div',
        { class: 'review' },
        h(
          'nav',
          { class: 'rail', 'aria-label': 'This batch' },
          h('ol', { class: 'rail-list' }, data.cards.map((entry, index) => railItem(entry, index, index === open))),
          h(
            'button',
            { type: 'button', class: 'btn btn-next', disabled: loading, 'data-fid': 'next-five', onclick: () => nextFive() },
            loading ? 'Loading…' : 'Next five',
          ),
          h('p', { class: 'keys muted' }, kbd('j'), kbd('k'), 'move between cards. ', kbd('n'), 'loads the next five.'),
        ),
        cardView(card, { id: 'review', focus: null, stale: state.review.stale.has(card.key), reload: () => reloadCard(card.key) }),
      );
    },
  });
}

function openCard(index, { focus = false } = {}) {
  state.review.open = index;
  render();
  const heading = document.getElementById('review-title');
  if (focus) heading?.focus();
  else heading?.scrollIntoView({ block: 'nearest' });
}

// Leaving a batch never drops a call that is not settled. A letter typed as a shortcut also never
// takes the batch away from words that have no call yet.
function nextFive({ key = false } = {}) {
  const cards = state.review.batch.data?.cards ?? [];
  const parts = cards.flatMap((card) => card.parts.map((part) => ({ card, part })));
  const open = parts.find(({ part }) => ['saving', 'unknown', 'unsaved'].includes(state.flows.get(part.key)?.phase));
  if (open) {
    toast(`“${open.card.title}” has a call that is not saved. Settle or dismiss it first, then load the next five.`);
    return;
  }
  const typed = parts.find(({ part }) => state.drafts.has(part.key) && !draftIsEmpty(state.drafts.get(part.key)));
  if (typed && key) {
    toast(`You typed on “${typed.card.title}” without making a call. Make the call first, or use the Next five button.`);
    return;
  }
  if (typed) toast('What you typed without making a call stays in its box. You can open the item again from the Dataset screen.');
  // A card left unfinished is passed over for now. So is a card the workbench queued after a re-mine, which
  // can have nothing left to judge and would otherwise come back every time. Both return when nothing else
  // is left, or after a reload.
  for (const card of cards) {
    const { done, total } = progress(card);
    if (done < total || card.lane === 'audit') state.review.passed.add(card.key);
  }
  loadBatch();
}

// An answer worked out before the latest change is thrown away and asked for again.
async function currentBatch() {
  for (let tries = 0; tries < BATCH_TRIES; tries += 1) {
    const data = await api.batch(BATCH_SIZE, [...state.review.passed]);
    if (data.seq >= state.head.seq) return data;
  }
  throw new ApiError('The dataset kept changing while the next five were chosen. Try again.');
}

async function loadBatch() {
  const { batch } = state.review;
  const pending = load(batch, currentBatch);
  render();
  if (!(await pending)) return;
  if (batch.status === 'ready') {
    state.review.open = 0;
    state.review.stale.clear();
    for (const [key, flow] of state.flows) {
      if (flow.phase === 'saved' || flow.phase === 'confirm') state.flows.delete(key);
    }
    const { passed } = state.review;
    const again = batch.data.cards.filter((card) => passed.has(card.key));
    if (again.length && again.length === batch.data.cards.length) {
      passed.clear();
      toast('You have seen every example that still needs a judgement. Here are the ones you passed over.');
    }
    const moved = batch.data.seq > state.head.seq;
    absorb(batch.data);
    if (moved) sync();
  }
  render();
  window.scrollTo({ top: 0 });
}

// A card that cannot be read again is marked, never left looking current.
async function refreshCards(batch) {
  const ticket = ++state.review.refresh;
  const fresh = await Promise.allSettled(batch.cards.map((card) => api.card(card.key)));
  if (ticket !== state.review.refresh || state.review.batch.data !== batch) return;
  batch.cards = batch.cards.map((card, index) => {
    if (fresh[index].status !== 'fulfilled') {
      state.review.stale.add(card.key);
      return card;
    }
    state.review.stale.delete(card.key);
    return { ...fresh[index].value, lane: card.lane, why: card.why };
  });
}

async function reloadCard(key) {
  const batch = state.review.batch.data;
  const ticket = state.review.refresh;
  let fresh;
  try {
    fresh = await api.card(key);
  } catch (error) {
    toast(error.message);
    return;
  }
  if (ticket !== state.review.refresh || state.review.batch.data !== batch) return;
  batch.cards = batch.cards.map((card) => (card.key === key ? { ...fresh, lane: card.lane, why: card.why } : card));
  state.review.stale.delete(key);
  render();
}

// ---- dataset

function facetChoices(kind) {
  const merged = new Map();
  for (const [facetKind, facets] of Object.entries(state.head.facets)) {
    if (kind && facetKind !== kind) continue;
    for (const facet of facets) {
      const seen = merged.get(facet.name);
      merged.set(facet.name, seen ? { ...seen, values: [...new Set([...seen.values, ...facet.values])] } : facet);
    }
  }
  return [...merged.values()];
}

function refilter() {
  state.items.offset = 0;
  repaint('filters', filterRegion);
  loadItems();
}

let searchTimer = 0;

function facetPicker() {
  const { filters } = state.items;
  const facets = facetChoices(filters.kind);
  const picked = facets.find((facet) => facet.name === state.items.picking) ?? null;
  const pickFacet = (name) => {
    state.items.picking = name;
    repaint('filters', filterRegion);
    focusFid('filter:value');
  };
  const pickValue = (value) => {
    if (!value) return;
    filters.facets.push([picked.name, value]);
    state.items.picking = '';
    refilter();
  };
  return [
    field(
      either('Attribute', 'Tag or check'),
      choose([['', 'Any'], ...facets.map((facet) => [facet.name, title(labelOf(facet))])], picked?.name ?? '', pickFacet, {
        'data-fid': 'filter:facet',
      }),
    ),
    picked
      ? field(
          `${title(labelOf(picked))} is`,
          choose([['', 'Choose…'], ...picked.values.map((value) => [value, value])], '', pickValue, { 'data-fid': 'filter:value' }),
        )
      : null,
  ];
}

function filterRegion() {
  const { filters } = state.items;
  const set = (name) => (value) => {
    filters[name] = value;
    refilter();
  };
  const search = h('input', {
    type: 'search',
    class: 'search',
    placeholder: 'Words in the heading or text',
    'data-fid': 'filter:search',
    oninput: (event) => {
      filters.q = event.target.value;
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => {
        state.items.offset = 0;
        loadItems();
      }, SEARCH_DELAY_MS);
    },
  });
  search.value = filters.q;
  const waiting = h('input', {
    type: 'checkbox',
    'data-fid': 'filter:waiting',
    onchange: (event) => set('waiting')(event.target.checked),
  });
  waiting.checked = filters.waiting;
  const kinds = [['', 'Everything'], ...Object.entries(KIND).map(([kind, [, many]]) => [kind, title(many)])];
  // The filter is on the decision. A decision to keep a claim still counts when its example is left out.
  const decisions = [
    ['', 'Keep or leave out'],
    ['in', 'Keep'],
    ['out', 'Leave out'],
  ];
  const deciders = [
    ['', 'Anyone'],
    ['judgement', 'A judgement'],
    ['rule', either('A rule', 'A lesson')],
    ['mined', either('The miner', 'A check')],
    ...either([['empty', 'An empty answer']], []),
  ];
  const removeFacet = (index) => () => {
    filters.facets.splice(index, 1);
    refilter();
  };
  return [
    h(
      'div',
      { class: 'filter-bar' },
      STUDIO ? null : field('Show', choose(kinds, filters.kind, set('kind'), { 'data-fid': 'filter:kind' })),
      field('Decision', choose(decisions, filters.decision, set('decision'), { 'data-fid': 'filter:decision' })),
      field('Decided by', choose(deciders, filters.by, set('by'), { 'data-fid': 'filter:by' })),
      facetPicker(),
      STUDIO ? null : h('label', { class: 'check' }, waiting, 'Waiting for the miner'),
      field('Search', search, 'search-field'),
    ),
    filters.decision === 'in' && !STUDIO
      ? h('p', { class: 'muted' }, 'A decision to keep is not always in the exported set. The “In the set?” column says where each item stands.')
      : null,
    filters.facets.length
      ? h(
          'ul',
          { class: 'active-filters', 'aria-label': 'Attribute filters' },
          filters.facets.map(([name, value], index) =>
            h(
              'li',
              null,
              h(
                'button',
                { type: 'button', class: 'chip chip-on', onclick: removeFacet(index) },
                `${title(facetLabel(name))} is ${value}`,
                h('span', { 'aria-hidden': 'true' }, ' ×'),
                h('span', { class: 'sr-only' }, ', remove this filter'),
              ),
            ),
          ),
        )
      : null,
  ];
}

function itemRow(row) {
  const open = () => openDrawer(row.card, row.key);
  const onRow = (event) => {
    if (!event.target.closest('button, a')) open();
  };
  return h(
    'tr',
    { class: 'item-row', onclick: onRow },
    h('td', null, h('button', { type: 'button', class: 'linklike', 'data-fid': `open:${row.key}`, onclick: open }, shortHeading(row.heading))),
    STUDIO ? null : h('td', null, title(KIND[row.kind][0])),
    h('td', null, outcomeBadge(row.outcome, rowContext(row))),
    h('td', null, facetTags(row)),
  );
}

function resultsRegion() {
  const { page, offset, filters } = state.items;
  const turn = (step) => () => {
    state.items.offset = Math.max(0, offset + step);
    loadItems();
  };
  const clear = () => {
    Object.assign(filters, blankFilters());
    refilter();
  };
  return loadable(page, {
    loading: either('Loading the items…', 'Loading the examples…'),
    retry: loadItems,
    ready: (data) => {
      if (!data.total) {
        return h(
          'div',
          { class: 'empty' },
          h('p', null, either('No item matches these filters.', 'No example matches these filters.')),
          h('button', { type: 'button', class: 'btn', onclick: clear }, 'Clear the filters'),
        );
      }
      const last = offset + data.rows.length;
      const updating = page.status === 'loading';
      return [
        h('p', { class: 'muted', role: 'status' }, `Showing ${offset + 1} to ${last} of ${data.total}`, updating ? '. Updating…' : ''),
        h(
          'div',
          { class: `table-wrap${updating ? ' is-updating' : ''}` },
          h(
            'table',
            { class: 'items' },
            h(
              'thead',
              null,
              h('tr', null, either(['Item', 'Kind', 'In the set?', 'Details'], ['Example', 'In the set?', 'Tags and checks']).map((label) => h('th', { scope: 'col' }, label))),
            ),
            h('tbody', null, data.rows.map(itemRow)),
          ),
        ),
        h(
          'div',
          { class: 'pager' },
          h('button', { type: 'button', class: 'btn', disabled: offset === 0, 'data-fid': 'page:prev', onclick: turn(-PAGE_SIZE) }, 'Previous'),
          h('span', { class: 'muted' }, `Page ${Math.floor(offset / PAGE_SIZE) + 1} of ${Math.ceil(data.total / PAGE_SIZE)}`),
          h('button', { type: 'button', class: 'btn', disabled: last >= data.total, 'data-fid': 'page:next', onclick: turn(PAGE_SIZE) }, 'Next'),
        ),
      ];
    },
  });
}

async function loadItems() {
  const { filters, offset, page } = state.items;
  const params = new URLSearchParams({ offset: String(offset), limit: String(PAGE_SIZE) });
  for (const name of ['kind', 'decision', 'by', 'q']) {
    if (filters[name]) params.set(name, filters[name]);
  }
  if (filters.waiting) params.set('waiting', 'true');
  for (const [facet, value] of filters.facets) params.append(`f.${facet}`, value);
  const pending = load(page, () => api.items(params));
  repaint('results', resultsRegion);
  if (await pending) repaint('results', resultsRegion);
}

function compareNote(diff) {
  const quiet = diffIsQuiet(diff);
  if (diff.rebase) {
    const between = either('The run was mined again between these versions.', 'The model wrote a new version between these.');
    return h('p', { class: 'muted' }, between, quiet ? either(' No item in the set changed.', ' No example in the set changed.') : '');
  }
  return quiet ? h('p', { class: 'muted' }, 'Nothing changed between these versions.') : null;
}

function compareRegion() {
  const { compare } = state;
  return loadable(state.versions, {
    loading: 'Loading the versions…',
    retry: () => load(state.versions, api.versions).then(render),
    ready: (versions) => {
      if (versions.length < 2) return h('p', { class: 'muted' }, 'There is one version so far, so there is nothing to compare.');
      const numbers = versions.map((entry) => entry.version);
      const to = compare.to ?? Math.max(...numbers);
      const from = compare.from ?? Math.max(...numbers.filter((number) => number < to), Math.min(...numbers));
      const options = versions.map((entry) => [String(entry.version), `v${entry.version}: ${summaryWords(entry.summary)}`]);
      const run = () => runCompare(from, to);
      const hide = () => {
        compare.shown = null;
        repaint('compare', compareRegion);
      };
      const pick = (side) => (value) => {
        compare[side] = Number(value);
        repaint('compare', compareRegion);
      };
      return [
        h(
          'div',
          { class: 'compare-bar' },
          field('Compare version', choose(options, String(from), pick('from'), { 'data-fid': 'compare:from' })),
          field('with version', choose(options, String(to), pick('to'), { 'data-fid': 'compare:to' })),
          h('button', { type: 'button', class: 'btn', 'data-fid': 'compare:run', onclick: run }, 'Compare'),
          compare.shown ? h('button', { type: 'button', class: 'btn btn-quiet', onclick: hide }, 'Close the comparison') : null,
        ),
        compare.shown
          ? loadable(compare.diff, {
              loading: 'Comparing…',
              retry: run,
              ready: (diff) => [diffView(diff, 'compare', `What changed from v${compare.shown[0]} to v${compare.shown[1]}`), compareNote(diff)],
            })
          : null,
      ];
    },
  });
}

async function runCompare(from, to) {
  const { compare } = state;
  compare.shown = [from, to];
  compare.diff = slot();
  const pending = load(compare.diff, () => api.diff(from, to));
  repaint('compare', compareRegion);
  if (await pending) repaint('compare', compareRegion);
}

function problemsBox() {
  const { problems } = state.head;
  if (!problems.length) return null;
  return h(
    'div',
    { class: 'warn', role: 'note' },
    h('p', { class: 'label' }, 'Problems the workbench reported'),
    h('ul', null, problems.map((problem) => h('li', null, problem))),
  );
}

function datasetScreen() {
  const funnel = Object.entries(state.head.funnel);
  return h(
    'div',
    { class: 'dataset' },
    funnel.length
      ? h(
          'p',
          { class: 'funnel' },
          h('span', { class: 'label' }, either('How the run was mined', 'How the set was made')),
          funnel.map(([name, total]) => h('span', null, h('strong', null, total), ' ', either(words(name), FUNNEL[name] ?? words(name)))),
        )
      : null,
    problemsBox(),
    STUDIO ? h('section', { id: 'tagcounts', class: 'block', 'aria-label': 'Examples by tag' }, tagCountsRegion()) : null,
    STUDIO ? h('section', { id: 'adding', class: 'block', 'aria-label': 'Add examples' }, addExamplesRegion()) : null,
    h('section', { id: 'compare', class: 'compare', 'aria-label': 'Compare two versions' }, compareRegion()),
    h('section', { id: 'filters', class: 'filters', 'aria-label': 'Filters' }, filterRegion()),
    h('section', { id: 'results', class: 'results', 'aria-label': 'Items' }, resultsRegion()),
  );
}

// ---- policy

// The change to retire a rule is built once, with a preview of exactly that change. It is built
// again only when the dataset moves under it.
function startRetire(view) {
  const retiring = {
    view,
    id: view.rule.id,
    say: view.say,
    change: newChange({ retire_rules: [view.rule.id] }),
    preview: slot(),
    busy: false,
    message: '',
    pending: null,
  };
  state.retiring = retiring;
  load(retiring.preview, () => api.preview(retiring.change)).then(() => {
    if (state.retiring === retiring) render();
  });
}

function askRetire(view) {
  startRetire(view);
  render();
  focusFid(`retire:yes:${view.rule.id}`);
}

function retireConfirm(retiring) {
  const { preview } = retiring;
  const done = () => {
    state.retiring = null;
    toast(`${either('Retired the rule.', 'Retired the lesson.')} ${sentence(readable(retiring.say))}`);
  };
  const cancel = () => {
    state.retiring = null;
    render();
    focusFid(`retire:${retiring.id}`);
  };
  const shown = preview.status === 'ready' && !preview.data.refused;
  return h(
    'div',
    { class: 'confirm', role: 'group', 'aria-label': either('Retire this rule', 'Retire this lesson') },
    loadable(preview, {
      loading: 'Working out what comes back…',
      retry: () => {
        startRetire(retiring.view);
        render();
      },
      ready: (diff) => (diff.refused ? refusedNote(diff.refused) : h('div', { class: 'diff' }, diffChanges(diff, `retire:${retiring.id}`))),
    }),
    holderButton(retiring, {
      label: either('Retire the rule', 'Retire the lesson'),
      busy: 'Retiring…',
      fid: `retire:yes:${retiring.id}`,
      extra: 'btn-primary',
      disabled: !shown,
      onclick: () => act(retiring, () => retiring.change, done),
    }),
    retiring.pending ? null : h('button', { type: 'button', class: 'btn', disabled: retiring.busy, onclick: cancel }, 'Cancel'),
    holderNote(retiring, 'Not retired.'),
  );
}

function ruleItem(view) {
  const retiring = state.retiring?.id === view.rule.id ? state.retiring : null;
  const against = view.exceptions.length;
  const origin = STUDIO ? lessonOrigin(view.rule) : null;
  return h(
    'li',
    { class: `rule${view.contested ? ' rule-contested' : ''}` },
    h(
      'div',
      { class: 'rule-head' },
      h('p', { class: 'rule-say' }, readable(view.say)),
      STUDIO ? lessonKind(view.rule) : null,
      view.contested
        ? h('span', { class: 'badge badge-wait' }, glyph('!'), 'Contested')
        : view.confirms
          ? null
          : h('span', { class: 'badge badge-wait' }, glyph('!'), 'No judgement supports this'),
    ),
    // A lesson's reason is often the note it came from, word for word. The note is then shown once, with its label.
    view.rule.because && view.rule.because !== origin?.text ? h('blockquote', null, view.rule.because) : null,
    STUDIO ? [checkLine(checkOf(view.rule)), origin ? noteQuote(origin) : null] : null,
    view.confirms || view.contested
      ? null
      : h(
          'p',
          { class: 'muted' },
          either(
            'None of your judgements agrees with this rule. Judge one of the items it decides, or retire it.',
            'None of your judgements agrees with this lesson. Judge one of the examples it decides, or retire it.',
          ),
        ),
    h(
      'ul',
      { class: 'facts' },
      h('li', null, `Decides ${either(count(view.decides, 'item', 'items'), count(view.decides, 'example', 'examples'))}`),
      h('li', null, count(view.confirms, 'judgement agrees', 'judgements agree')),
      h('li', null, count(against, 'judgement disagrees', 'judgements disagree')),
      h('li', null, `Added by ${view.added_by}`),
    ),
    against
      ? disclosure(`against:${view.rule.id}`, 'The judgements that disagree', h('ul', { class: 'exceptions' }, view.exceptions.map(exceptionRow)))
      : null,
    retiring
      ? retireConfirm(retiring)
      : h(
          'button',
          { type: 'button', class: 'btn', disabled: isBusy(), 'data-fid': `retire:${view.rule.id}`, onclick: () => askRetire(view) },
          'Retire',
        ),
  );
}

function contestItem(contest) {
  return h(
    'li',
    { class: 'contest' },
    h('p', null, readable(contest.say)),
    h('ul', { class: 'exceptions' }, contest.exceptions.map(exceptionRow)),
    h('button', { type: 'button', class: 'btn btn-primary', onclick: () => openContest([contest]) }, 'Settle this'),
  );
}

function applyTidy(proposal) {
  const done = (receipt) => toast(`Applied. ${sentence(proposal.say)} ${setWords(receipt.diff)}`);
  apply(proposal, state.tidy, { done });
}

function policyBlocks(policy) {
  const budget = state.head.health.rule_budget;
  return [
    policy.contests.length ? block('Needs your decision', h('ul', { class: 'plain-list' }, policy.contests.map(contestItem))) : null,
    block(
      `${either('Rules', 'Lessons')} (${policy.rules.length} of ${budget})`,
      policy.rules.length
        ? h('ul', { class: 'rules' }, policy.rules.map(ruleItem))
        : h(
            'p',
            { class: 'muted' },
            either(
              'No rules yet. A rule appears when you apply a judgement to similar items.',
              'No lessons yet. A lesson appears when you apply a judgement to similar examples.',
            ),
          ),
    ),
    STUDIO ? waitingLessons() : null,
    STUDIO ? rememberedBlock() : null,
    block(
      'Tidy-up',
      policy.tidy.length
        ? [
            h('p', { class: 'muted' }, either('One-off judgements that one rule could cover.', 'One-off judgements that one lesson could cover.')),
            h('ol', { class: 'ladder' }, policy.tidy.map((proposal) => proposalRow(proposal, state.tidy, () => applyTidy(proposal)))),
          ]
        : h('p', { class: 'muted' }, 'Nothing to tidy up.'),
    ),
    block(
      'One-offs',
      policy.one_offs.length
        ? [
            h('p', { class: 'muted' }, either('Judgements that change the set and that no rule explains, by reason.', 'Judgements that change the set and that no lesson explains, by reason.')),
            h(
              'ul',
              { class: 'one-offs' },
              policy.one_offs.map((group) =>
                h(
                  'li',
                  { class: 'one-off' },
                  group.reason ? h('blockquote', null, group.reason) : h('p', { class: 'muted' }, 'No reason given.'),
                  rowList(group.rows),
                ),
              ),
            ),
          ]
        : h('p', { class: 'muted' }, 'No one-off judgements.'),
    ),
    STUDIO
      ? null
      : block(
          'Waiting for the miner',
          policy.waiting.length
            ? [h('p', { class: 'muted' }, 'You want these in. They can ship after the next mining run.'), rowList(policy.waiting)]
            : h('p', { class: 'muted' }, 'Nothing is waiting.'),
        ),
  ];
}

function exportBlock() {
  const { health, version, problems } = state.head;
  const exporting = state.exporting;
  const checks = [
    [health.trust >= health.target, `Trust is ${percent(health.trust)}. The target is ${percent(health.target)}.`],
    [
      health.contested === 0,
      health.contested
        ? `${either(count(health.contested, 'rule is', 'rules are'), count(health.contested, 'lesson is', 'lessons are'))} contested. Settle that first.`
        : either('No rule is contested.', 'No lesson is contested.'),
    ],
    ...either(
      [
        [
          null,
          health.waiting
            ? `${count(health.waiting, 'item waits', 'items wait')} for the miner and will not be exported.`
            : 'Nothing waits for the miner.',
        ],
      ],
      [],
    ),
    ...problems.map((problem) => [null, problem]),
  ];
  if (!health.ready && checks.every(([ok]) => ok !== false)) {
    checks.unshift([false, 'The workbench does not count the set as ready. Export shows its reason.']);
  }
  const mark = (ok) => (ok === null ? ['note', 'Note'] : ok ? ['ok', 'Met'] : ['no', 'Not met']);
  const done = (receipt, change, handoff) => {
    exporting.done = { info: receipt.export, version: receipt.version, handoff };
  };
  const { done: result } = exporting;
  return block(
    'Export',
    h('p', { class: health.ready ? 'ready' : 'not-ready' }, health.ready ? [glyph('✓'), 'Ready to export.'] : 'Not ready yet.'),
    h(
      'ul',
      { class: 'checks' },
      checks.map(([ok, text]) => h('li', { class: `check-${mark(ok)[0]}` }, h('strong', null, mark(ok)[1]), ' ', text)),
    ),
    h(
      'p',
      { class: 'muted' },
      `${health.judged} of ${count(health.cases_in, 'example', 'examples')} fully judged. `,
      `${health.spot.yes} of ${count(health.spot.n, 'spot check', 'spot checks')} kept as they were. `,
      `${health.missed.yes} of ${count(health.missed.n, 'left-out check', 'left-out checks')} should have been in. `,
      `${count(health.special_cases, 'judgement stands', 'judgements stand')} as a special case.`,
    ),
    holderButton(exporting, {
      label: `Export ${either('dataset v', 'version ')}${version}`,
      busy: 'Exporting…',
      fid: 'export',
      extra: health.ready ? 'btn-primary' : '',
      onclick: () => act(exporting, () => newChange({ export: true }), done),
    }),
    holderNote(exporting, 'Not exported.'),
    result?.info
      ? h(
          'div',
          { class: 'exported' },
          h(
            'p',
            null,
            glyph('✓'),
            either(
              `Exported dataset v${result.version}: ${count(result.info.cases, 'example', 'examples')}, ${count(result.info.claims, 'claim', 'claims')}.`,
              `Exported version ${result.version}: ${count(result.info.cases, 'example', 'examples')}.`,
            ),
          ),
          !STUDIO && result.info.listed !== result.info.claims
            ? h(
                'p',
                { class: 'muted' },
                `The files hold ${count(result.info.listed, 'answer', 'answers')}. A claim that belongs to more than one example is written under each of them.`,
              )
            : null,
          h('div', { class: 'copy-line' }, h('code', null, result.info.dir), copyButton(result.info.dir)),
          h(
            'ul',
            { class: 'files' },
            Object.entries(result.info.files).map(([name, where]) =>
              h('li', null, h('code', null, name), where && where !== name ? h('span', { class: 'muted' }, ' ', where) : null),
            ),
          ),
          handoffNote(result.handoff, false),
        )
      : null,
  );
}

function scoreBar(label, share, number) {
  const track = h('span', { class: 'bar' }, h('span', { class: 'bar-fill' }));
  track.style.setProperty('--fill', `${Math.max(0, Math.min(1, share)) * 100}%`);
  return h('p', { class: 'bar-row' }, h('span', { class: 'bar-label' }, label), track, h('span', { class: 'bar-number' }, number));
}

function scoreboard(versions) {
  const most = Math.max(1, ...versions.map((entry) => entry.cases_in));
  return h(
    'ol',
    { class: 'score' },
    [...versions].reverse().map((entry) =>
      h(
        'li',
        { class: 'score-row' },
        h('p', null, h('strong', null, `v${entry.version}`), ' ', summaryWords(entry.summary)),
        entry.at ? h('p', { class: 'muted' }, entry.reviewer, ' · ', timeEl(entry.at)) : null,
        scoreBar('Trust', entry.trust, percent(entry.trust)),
        scoreBar('Examples', entry.cases_in / most, String(entry.cases_in)),
      ),
    ),
  );
}

// The note is sent as it was written when the change was built. The box is emptied only when it
// still holds exactly that.
async function addNote() {
  const note = state.note;
  if (!note.pending && !note.text.trim()) {
    focusFid('note');
    return;
  }
  note.saved = null;
  const build = () => newChange({ requests: [{ id: uuid(), kind: 'note', actor: null, actor_kind: null, text: note.text, about: null }] });
  await act(note, build, (receipt, change, handoff) => {
    const [{ text }] = change.requests;
    const leftover = note.text !== text;
    if (!leftover) note.text = '';
    note.saved = { leftover, handoff };
  });
}

// The box for a note about the whole set, with its button and what became of the note.
function noteBox() {
  const note = state.note;
  const box = h('textarea', {
    class: 'note',
    rows: '2',
    placeholder: 'For example: we need more examples where nothing is wrong.',
    'aria-label': 'A note for the miner',
    disabled: note.busy,
    'data-fid': 'note',
    oninput: (event) => {
      note.text = event.target.value;
    },
  });
  box.value = note.text;
  return [
    box,
    holderButton(note, { label: 'Add the note', busy: 'Adding…', fid: 'note:add', onclick: addNote }),
    note.pending
      ? h(
          'p',
          { class: 'error', role: 'alert' },
          'The workbench did not confirm the note. ',
          note.message,
          ' Try again sends the note as you first wrote it. Anything you change in the box now is not sent.',
        )
      : holderNote(note, 'Not added. Your note is still in the box.'),
    note.saved
      ? [
          h(
            'p',
            { class: note.saved.leftover ? 'warn' : 'muted', role: 'status' },
            note.saved.leftover
              ? 'Your note is saved as you first wrote it. What you changed after that is still in the box and is not saved.'
              : 'Your note is saved.',
          ),
          handoffNote(note.saved.handoff, true),
        ]
      : null,
  ];
}

function requestsBlock() {
  const requests = state.policy.data?.requests ?? [];
  const requestItem = (request) =>
    request.kind === 'actor'
      ? h('li', null, h('span', { class: 'request-kind' }, 'Actor'), `Treat ${request.actor} as ${words(request.actor_kind ?? 'unknown')}.`)
      : h('li', null, h('span', { class: 'request-kind' }, 'Note'), request.text);
  return block(
    either('Requests for the miner', 'Your notes about the whole set'),
    requests.length ? h('ul', { class: 'requests' }, requests.map(requestItem)) : h('p', { class: 'muted' }, either('No requests yet.', 'No notes yet.')),
    STUDIO ? null : [h('p', { class: 'label' }, 'Add a note for the miner'), noteBox()],
  );
}

function handoffParts(handoff) {
  const actors = Object.entries(handoff.actors);
  const empty = !handoff.rulings.length && !actors.length && !handoff.notes.length;
  return [
    empty ? h('p', { class: 'muted' }, 'Nothing to hand off yet.') : null,
    handoff.rulings.length
      ? [
          h('p', { class: 'label' }, 'Items you want in. The miner has to look at them again.'),
          h(
            'ul',
            { class: 'rulings' },
            handoff.rulings.map((ruling) =>
              h(
                'li',
                null,
                opener(ruling.item, ruling.item, ruling.heading),
                h('p', { class: 'muted' }, 'The miner said: ', ruling.mined_why || 'no reason given'),
                ruling.text ? h('blockquote', null, ruling.text) : null,
              ),
            ),
          ),
        ]
      : null,
    actors.length
      ? [
          h('p', { class: 'label' }, 'Who to treat differently'),
          h('ul', { class: 'plain-list' }, actors.map(([actor, kind]) => h('li', null, `Treat ${actor} as ${kind}.`))),
        ]
      : null,
    handoff.notes.length
      ? [h('p', { class: 'label' }, 'Notes'), h('ul', { class: 'plain-list' }, handoff.notes.map((text) => h('li', null, text)))]
      : null,
    handoff.command
      ? [h('p', { class: 'label' }, 'The command to run next'), h('pre', { class: 'command' }, handoff.command), copyButton(handoff.command)]
      : null,
    handoff.spec_next ? h('p', { class: 'muted' }, 'Patched spec: ', h('code', null, handoff.spec_next)) : null,
  ];
}

function policyScreen() {
  const reload = (target, fetcher) => () => load(target, fetcher).then(render);
  return h(
    'div',
    { class: 'policy' },
    STUDIO
      ? state.studio.view && StudioKit.modelLine(state.studio.view.model)
      : h(
          'p',
          { class: 'muted' },
          state.head.model === null ? 'No model is connected. Everything here works without one.' : `Connected model: ${state.head.model}.`,
        ),
    h(
      'div',
      { class: 'policy-grid' },
      h(
        'div',
        { class: 'policy-main' },
        loadable(state.policy, { loading: 'Loading the rules…', retry: reload(state.policy, api.policy), ready: policyBlocks }),
      ),
      h(
        'div',
        { class: 'policy-side' },
        exportBlock(),
        block(
          'Version history',
          loadable(state.versions, { loading: 'Loading the versions…', retry: reload(state.versions, api.versions), ready: scoreboard }),
        ),
        requestsBlock(),
        STUDIO
          ? briefBlock()
          : block(
              'Hand-off to the miner',
              problemsBox(),
              loadable(state.handoff, { loading: 'Loading the hand-off…', retry: reload(state.handoff, api.handoff), ready: handoffParts }),
            ),
      ),
    ),
  );
}

// ---- studio
//
// Everything below is for a project of the eval studio. A model wrote the set from a plan, and it
// writes the next version from the expert's notes. Nothing here runs for a mined run.

const STOPPED = ['failed', 'interrupted'];
const BRIEF_CHARS = 4000;
const MAX_MORE = 400;
const FUNNEL = table({ episodes: 'written or imported', admitted: 'passed the checks', rejected: 'left out by a check' });

// The engine words a card for a mined run. A studio project says the same reason in its own words:
// what the engine says, the lane to show, and what to say in its place.
const STUDIO_WHY = [
  ['Check the new mining result.', 'New since your last version', 'The model wrote or changed this for the latest version.'],
  ['The new run does not offer the correction you made.', 'New since your last version', 'The new version does not have the correction you made.'],
  ['Check this rule.', LANE.audit, 'Check this lesson.'],
  ['Your judgement disagrees with this rule.', LANE.audit, 'Your judgement disagrees with this lesson.'],
  ['Review values you have not judged yet.', LANE.cover, 'It has tags you have not judged yet.'],
];

// The server words every label. A name such as names_the_season is spelled out.
const labelOf = (facet) => either(facet.label, words(facet.label));
// "case:x-1" and "claim:x-1/a" are the example x-1 and its answer.
const exampleOf = (key) => key.slice(key.indexOf(':') + 1).split('/')[0];
// What one line of a change stands for: an item of a mined run, an example of a studio set.
const entryOf = (key) => either(key, exampleOf(key));
const shortHeading = (heading) => either(heading, heading.replace(/^Answer · /, ''));

// Engine sentences name a tag or a check by its raw name. A name such as names_the_season is spelled out.
const studioChecks = () => state.studio.view?.plan?.checks ?? [];

function readable(text) {
  if (!STUDIO || !state.head) return text;
  const checks = studioChecks();
  const names = [...Object.values(state.head.facets).flatMap((facets) => facets.map((facet) => facet.name)), ...checks.map((check) => check.name)];
  const plain = names.filter((name) => name.includes('_')).reduce((out, name) => out.replaceAll(name, words(name)), text);
  return checks.reduce((out, check) => out.replaceAll(`${words(check.name)} is ${check.bad}`, failsWords(check.name)), plain);
}

function laneWords(card) {
  const lane = LANE[card.lane] ?? card.lane;
  if (!STUDIO) return { lane, why: card.why };
  if (card.lane === 'leftout') return { lane, why: `A check left this out: ${sentence(readable(card.why))} Say if it should be in.` };
  const known = STUDIO_WHY.find(([engine]) => card.why.startsWith(engine));
  if (!known) return { lane, why: readable(card.why) };
  return { lane: known[1], why: `${known[2]}${readable(card.why.slice(known[0].length))}` };
}

// A version's summary comes from the engine in the words of a mined run. On an eval set a new revision is
// made by the model, by an edit of the expert and by an undo alike, so the words name no author.
function summaryWords(summary) {
  if (!STUDIO) return summary;
  return summary
    .replace('Mined set', 'The first set')
    .replace(/(, )?Rebased on the new run/, (_, joined) => (joined ? ', the examples changed' : 'The examples changed'))
    .replace(/\b(new|retired) rule(s?)\b/g, '$1 lesson$2')
    .replace(/\b(\d+) requests?\b/, (_, n) => count(Number(n), 'note', 'notes'));
}

// A new example that a lesson leaves out is one of these: it was not in the set and still is not.
function quietWords(same) {
  const out = same.filter((flip) => !flip.ships[1]).length;
  const stay = (n, where) => (n ? `${count(n, 'example stays', 'examples stay')} ${where}. ` : '');
  return `${stay(out, 'out of the set')}${stay(same.length - out, 'in the set')}Only the reason changes.`;
}

// A studio example and its one answer always move together, so a change lists the answer only.
function listedFlips(flips) {
  if (!STUDIO) return flips;
  const answered = new Set(flips.filter((flip) => kindOf(flip.key) === 'claim').map((flip) => exampleOf(flip.key)));
  return flips.filter((flip) => kindOf(flip.key) !== 'case' || !answered.has(exampleOf(flip.key)));
}

// The expert judges only the answer. Keeping it keeps its example too, so the example does not
// come back to be judged on its own.
function studioJudgements(card, part, decision) {
  const own = judgementFor(part, decision);
  const example = card.parts.find((other) => other.kind === 'case');
  if (decision !== 'in' || part.kind !== 'claim' || !example || example.judged?.judgement.decision === 'in') return [own];
  return [own, judgementFor(example, 'in')];
}

function studioCard(card, host) {
  const example = card.parts.find((part) => part.kind === 'case') ?? null;
  const answer = card.parts.find((part) => part.kind === 'claim') ?? null;
  const input = card.input ?? example?.view.input ?? null;
  const { lane, why } = laneWords(card);
  return h(
    'article',
    { class: 'card', 'aria-labelledby': `${host.id}-title` },
    staleNote(host),
    h(
      'header',
      { class: 'card-head' },
      h('p', { class: 'card-why' }, h('span', { class: 'lane' }, lane), why),
      h('div', { class: 'card-title' }, h('h2', { id: `${host.id}-title`, tabindex: '-1' }, card.title)),
      answer ? [outcomeBadge(answer.outcome, partContext(answer)), ruleNote(answer.outcome)] : null,
    ),
    input ? h('section', { class: 'group' }, h('h3', { class: 'group-title' }, 'What the assistant is asked'), h('pre', { class: 'input-text' }, input)) : null,
    answer
      ? h(
          'section',
          { class: 'group', 'aria-label': `The answer to ${card.title}` },
          h('h3', { class: 'group-title' }, 'The answer it should give'),
          texts(answer.view.texts, answer.outcome.edits),
          evidence(answer),
          answer.judged ? judgementWords(answer.judged.judgement, answer.judged, answer.mined.decision === 'out' ? VERDICT.candidate : VERDICT.kept) : null,
          controls(card, answer, host),
          afterBlock(answer, host),
        )
      : h('p', { class: 'control-note' }, 'This example has no answer.'),
  );
}

// ---- studio: the stream

// The open example of the stream is judged with the bar of a card: one click to keep it or to leave it out, and
// the tag boxes. Its text is edited in place, so there is no box for a note. What the engine offers after a
// call shows only when there is something to apply to similar examples. The material the answer was written
// from is read with the text, so it goes under the text and takes no room in the bar.
function streamJudge(card, host) {
  const part = card.parts.find((one) => one.kind === 'claim');
  if (!part) return { under: null, bar: h('p', { class: 'control-note' }, 'This example has no answer.') };
  const flow = state.flows.get(part.key) ?? { phase: 'idle' };
  const off = host.stale || host.loading || isBusy();
  const more = flow.phase === 'saved' && (flow.applied || flow.leftover || flow.receipt.suggestions.length > 0);
  return {
    under: evidence(part),
    bar: [
      staleNote(host),
      flow.phase === 'confirm' ? confirmBar(card, part, flow, host, off) : callBar(card, part, host, { off, saving: flow.phase === 'saving' }),
      flow.phase === 'unknown' ? unknownNote(part, flow, host) : null,
      flow.phase === 'unsaved' ? unsavedNote(part, flow, host) : null,
      more ? afterBlock(part, host) : null,
    ],
  };
}

// `hold` counts as a refresh, so the buttons that change the set are off while the stream changes it.
const stream = STUDIO
  ? Stream.mount({
      base: BASE,
      call,
      uuid,
      toast,
      keepFocus,
      focusFid,
      card: api.card,
      judge: streamJudge,
      studio: () => state.studio,
      readStudio: loadStudio,
      stopJob,
      async hold(work) {
        refreshing += 1;
        try {
          return await work();
        } finally {
          refreshing -= 1;
        }
      },
      // A landing moves the head and no more. What a receipt offers to apply to similar examples belongs to
      // a judgement of the expert, and an edit, a landing and an undo are not one.
      async landed(receipt) {
        if (receipt) absorb({ seq: receipt.seq, version: receipt.version, health: receipt.health });
        await refresh();
        redraw();
      },
      // `ids` are the examples in the set now. The block that follows a judgement goes with its example: when a
      // change replaces the example, the block goes too, so an undo that brings the example back opens nothing.
      present(ids) {
        for (const [key, flow] of state.flows) {
          if (flow.phase === 'saved' && !ids.has(exampleOf(key))) state.flows.delete(key);
        }
      },
    })
  : null;

// ---- studio: the view and its calls

// The page stays on one eval set, so it has one visit. Every studio call goes through it, and every view
// it takes comes back through `takeStudio`, newest last, whichever call or which read brought it.
const studioVisit = STUDIO
  ? StudioKit.visit(BASE, {
      onView(view) {
        takeStudio(view);
        // The stream draws what a view changed and no more. A whole redraw on every read would replace a
        // button between the press and the release of a click.
        if (state.tab !== 'stream') redraw();
      },
      // The stream has the one timer that asks again after a read that failed.
      onError(message) {
        state.studio.error = message;
        stream.lost();
        render();
        return true;
      },
    })
  : null;

function takeStudio(view) {
  const { studio } = state;
  const before = studio.view;
  if (view.project.stage !== 'open') {
    studioVisit.leave();
    location.replace(`/#p=${encodeURIComponent(view.project.id)}`);
    return;
  }
  Object.assign(studio, { view, error: '' });
  // A question about a line that is no longer listed is over, whichever screen is open when the view comes.
  // The line can come back when a newer one goes.
  if (!view.prefs?.some((pref) => pref.id === studio.forgetting)) studio.forgetting = null;
  document.title = `${view.project.name} · Eval studio`;
  stream.take(view);
  const [was, job] = [before?.job, view.job];
  if (was && job && was.id === job.id && was.state === 'running' && job.state !== 'running') toast(job.say);
}

// It gives whether the server answered. A read that failed is told to the stream, which asks again.
async function loadStudio() {
  try {
    await studioVisit.view();
    return true;
  } catch (error) {
    if (error instanceof StudioKit.Gone) return false;
    state.studio.error = error.message;
    stream.lost();
    return false;
  }
}

// One studio call at a time. What the server says when it fails is shown as written, in its area.
// A sentence is about the last action, so a new action takes every earlier sentence away.
// A control that is off while the work runs cannot hold the focus, so the focus goes back to it after.
async function studioRun(area, say, work) {
  const { studio } = state;
  if (studio.doing) return;
  const mark = focusMark();
  studio.doing = { area, say };
  studio.said = {};
  redraw();
  try {
    await work();
  } catch (error) {
    if (!(error instanceof StudioKit.Sorry)) console.error(error);
    studio.said[area] = error instanceof StudioKit.Sorry ? error.message : 'Something went wrong in the page. Reload it and try again.';
  }
  studio.doing = null;
  redraw();
  if (typeof mark === 'string' && focusMark() === null) focusFid(mark);
}

async function startJob(kind, count = null, id = uuid()) {
  await studioRun('job', 'Starting…', async () => {
    try {
      await studioVisit.start({ id, kind, count });
    } catch (error) {
      // A refusal often means this page is behind, for example on a job that another window started.
      if (error instanceof StudioKit.Sorry) await studioVisit.view().catch(() => {});
      throw error;
    }
  });
  // The button that started the job is off while it runs, so the focus goes to the one live control.
  if (focusMark() === null) focusFid('job:stop');
}

// The same id is the same job, so the server goes on from the model calls that already finished.
const runJobAgain = () => startJob(state.studio.view.job.kind, null, state.studio.view.job.id);
async function stopJob() {
  await studioRun('job', 'Stopping…', async () => {
    await studioVisit.cancel(state.studio.view.job.id);
    if (state.studio.view.job?.state === 'cancelled') toast('Stopped. The set is as it was.');
  });
  if (focusMark() === null) focusFid('adding:write');
}

// ---- studio: jobs

// What the newest job is doing, in the server's words, with the one thing the expert can do about it.
function jobLine() {
  const { view, doing, said } = state.studio;
  const job = view.job;
  const failed = said.job ? h('p', { class: 'error', role: 'alert' }, said.job) : null;
  if (doing?.area === 'job') return h('p', { class: 'loading', role: 'status' }, doing.say);
  if (!job) return failed;
  if (job.state === 'running') {
    return [
      h(
        'div',
        { class: 'job' },
        h('p', { class: 'job-title' }, StudioKit.JOB[job.kind]),
        job.steps.length ? StudioKit.stepsView(job) : h('p', null, job.say),
        h('p', { class: 'muted' }, 'This can take a few minutes. The work goes on if you close this page.'),
        h('button', { type: 'button', class: 'btn btn-small', disabled: Boolean(doing), 'data-fid': 'job:stop', onclick: stopJob }, 'Stop'),
      ),
      failed,
    ];
  }
  if (STOPPED.includes(job.state)) {
    return [
      h(
        'div',
        { class: 'error', role: 'alert' },
        h('p', null, h('strong', null, `${StudioKit.JOB[job.kind]} did not finish. `), job.say),
        h('button', { type: 'button', class: 'btn', disabled: Boolean(doing), 'data-fid': 'job:again', onclick: runJobAgain }, 'Run again'),
      ),
      failed,
    ];
  }
  return failed;
}

// ---- studio: lessons

function noteQuote(note) {
  const where = note.item ? `Your note on “${shortHeading(note.title) || 'an example'}”` : 'Your note about the whole set';
  return h('div', { class: 'note-quote' }, h('p', { class: 'label' }, where), h('blockquote', null, note.text));
}

const checkOf = (rule) => (state.studio.view?.plan?.checks ?? []).find((check) => rule.when.some((term) => term.facet === check.name)) ?? null;

// Code checks a lesson that reads only tags. The model reads a lesson that rests on a question it
// answers for every example.
function lessonKind(rule, check = checkOf(rule)) {
  return h('span', { class: `lesson-kind${check ? ' lesson-model' : ''}` }, check ? 'Read by the model' : 'Checked by code');
}

const checkLine = (check) => (check ? h('p', { class: 'muted' }, 'For every answer the model asks: ', h('q', null, check.question)) : null);

// ---- studio: dataset

const tagFacets = () => (state.head.facets.claim ?? []).filter((facet) => facet.editable);
const ITEMS_PAGE = 200;

// Every answer in the set, read a page at a time. The counts are made from these rows, because a count the
// server makes for one value goes by the value the example was written with, not by a correction.
async function answersInSet() {
  const rows = [];
  for (let total = Infinity; rows.length < total; ) {
    const params = new URLSearchParams({ kind: 'claim', decision: 'in', offset: String(rows.length), limit: String(ITEMS_PAGE) });
    const page = await api.items(params);
    if (!page.rows.length) break;
    rows.push(...page.rows);
    total = page.total;
  }
  return rows;
}

async function loadTagCounts() {
  const names = tagFacets().map((facet) => facet.name);
  const counted = async () => {
    const rows = await answersInSet();
    const corrected = rows.filter((row) => names.some((name) => name in row.outcome.edits)).length;
    return { totals: StudioKit.tagTotals(rows, names), corrected };
  };
  if (await load(state.studio.tags, counted)) repaint('tagcounts', tagCountsRegion);
}

function tagCountsRegion() {
  const facets = tagFacets();
  const { filters } = state.items;
  const show = (name, value) => () => {
    if (!filters.facets.some(([facet, picked]) => facet === name && picked === value)) filters.facets.push([name, value]);
    filters.decision = 'in';
    refilter();
    document.getElementById('results')?.scrollIntoView({ block: 'start' });
  };
  const values = (facet, totals) =>
    facet.values.map((value) =>
      h(
        'li',
        null,
        h(
          'button',
          { type: 'button', class: 'chip tagcount-value', 'data-fid': `tag:${facet.name}\n${value}`, onclick: show(facet.name, value) },
          value,
          ' ',
          h('strong', null, totals[facet.name]?.[value] ?? 0),
          h('span', { class: 'sr-only' }, ' in the set. Show them.'),
        ),
      ),
    );
  return [
    h('h2', null, 'Examples in the set, by tag'),
    facets.length
      ? loadable(state.studio.tags, {
          loading: 'Counting…',
          retry: loadTagCounts,
          ready: ({ totals, corrected }) => [
            h(
              'div',
              { class: 'tagcounts' },
              facets.map((facet) => h('div', { class: 'tagcount' }, h('p', { class: 'label' }, title(labelOf(facet))), h('ul', { class: 'tagcount-values' }, values(facet, totals)))),
            ),
            corrected
              ? h(
                  'p',
                  { class: 'muted' },
                  `${count(corrected, 'example has', 'examples have')} a tag you corrected. ${corrected === 1 ? 'It is' : 'They are'} counted under the corrected value. `,
                  'The list below still finds an example by the value it was written with, so it can show one more or one less than the count.',
                )
              : null,
          ],
        })
      : h('p', { class: 'muted' }, 'This set has no tags.'),
  ];
}

// ---- studio: files of the expert's own

function addFiles(files) {
  const { adding } = state.studio;
  studioRun('adding', files.length === 1 ? `Reading ${files[0].name}…` : `Reading ${files.length} files…`, async () => {
    const problems = files.map((file) => StudioKit.fileProblem(file, 'set')).filter(Boolean);
    if (problems.length) throw new StudioKit.Sorry(problems.join(' '));
    for (const file of files) {
      const text = await studioVisit.wait(StudioKit.readFile(file));
      await studioVisit.upload({ role: 'set', name: file.name, text, mapping: {} });
      adding.texts.set(file.name, text);
    }
  });
}

// The server reads the columns again from the same text, so the page keeps the text until the import starts.
function remapFile(file, column, role) {
  const { adding } = state.studio;
  const { mapping, displaced } = StudioKit.remapped(file.columns, column, role);
  studioRun('adding', 'Reading the columns again…', async () => {
    await studioVisit.upload({ role: 'set', name: file.name, text: adding.texts.get(file.name), mapping });
    if (displaced.length) toast(`A set has one column for ${StudioKit.ROLE[role].toLowerCase()}. ${displaced.join(', ')} is now set to “${StudioKit.ROLE.ignore}”.`);
  });
}

async function removeFile(file) {
  await studioRun('adding', `Removing ${file.name}…`, async () => {
    await studioVisit.remove(file.id);
    state.studio.adding.texts.delete(file.name);
    toast(`Removed ${file.name}.`);
  });
  if (focusMark() === null) focusFid('adding:file');
}

async function importFile() {
  await studioRun('job', 'Starting…', async () => {
    await studioVisit.start({ id: uuid(), kind: 'import', count: null });
    state.studio.adding.texts.clear();
  });
  if (focusMark() === null) focusFid('job:stop');
}

// One set file: its name and size, and on demand how its columns are used.
function setFileItem(file, off) {
  const held = state.studio.adding.texts.has(file.name);
  return h(
    'li',
    { class: 'adding-file' },
    h(
      'p',
      { class: 'adding-file-head' },
      h('strong', null, file.name),
      h('span', { class: 'muted' }, count(file.rows, 'example', 'examples')),
      held ? h('span', { class: 'tag' }, 'Added now') : null,
      h('button', { type: 'button', class: 'btn btn-small', disabled: off, 'data-fid': `adding:remove:${file.id}`, 'aria-label': `Remove ${file.name}`, onclick: () => removeFile(file) }, 'Remove'),
    ),
    file.problems.length ? h('ul', { class: 'warn' }, file.problems.map((problem) => h('li', null, problem))) : null,
    StudioKit.roleClashes(file.columns).map((clash) => h('p', { class: 'warn' }, clash)),
    file.columns.length
      ? disclosure(
          `adding:columns:${file.id}`,
          `How the ${count(file.columns.length, 'column is', 'columns are')} used`,
          [
            h('p', { class: 'muted' }, held ? 'Each column with its first values. Change a column if the guess is wrong.' : 'Each column with its first values. To change how a column is used, choose the file again.'),
            StudioKit.columnsTable(file, held && !off ? (column, role) => remapFile(file, column, role) : null),
          ],
          null,
        )
      : null,
  );
}

function addExamplesRegion() {
  const { view, adding, doing, said } = state.studio;
  if (!view) return null;
  const files = view.files.filter((file) => file.role === 'set' && !file.used);
  const waits = view.proposal ? 'Apply or discard the open proposal first.' : view.job?.state === 'running' ? 'The model is at work.' : '';
  const off = Boolean(doing) || Boolean(waits);
  const number = h('input', {
    type: 'number',
    class: 'count-input',
    min: '1',
    max: String(MAX_MORE),
    step: '1',
    disabled: off || !view.model.connected,
    'data-fid': 'adding:count',
    oninput: (event) => {
      adding.count = Math.max(1, Math.min(MAX_MORE, Math.round(Number(event.target.value)) || 1));
    },
  });
  number.value = String(adding.count);
  return [
    h('h2', null, 'Add examples'),
    // With nothing recorded on the set yet the server has no change to show, so it adds the examples at once.
    h(
      'p',
      { class: 'muted' },
      state.head.seq === 0
        ? 'You have not judged an example or written a note yet, so new examples go straight into the set.'
        : 'Either way you get a proposal first. Nothing joins the set until you apply it.',
    ),
    waits ? h('p', { class: 'muted' }, waits) : null,
    h(
      'div',
      { class: 'adding' },
      h(
        'div',
        { class: 'adding-way' },
        h('h3', null, 'Have the model write more'),
        h(
          'div',
          { class: 'adding-row' },
          field('How many', number),
          h(
            'button',
            { type: 'button', class: 'btn btn-primary', disabled: off || !view.model.connected, 'data-fid': 'adding:write', onclick: () => startJob('generate', adding.count) },
            'Write more examples',
          ),
        ),
        h('p', { class: 'muted' }, view.model.connected ? 'The model follows the plan, your lessons and your notes.' : view.model.why_not || 'No model is connected.'),
        adding.texts.size && view.model.connected
          ? h('p', { class: 'muted' }, 'This also adds the examples of a file below that is not in the set yet. Remove the file first if you do not want that.')
          : null,
      ),
      h(
        'div',
        { class: 'adding-way' },
        h('h3', null, 'Add examples of your own'),
        h('p', { class: 'muted' }, '.csv, .json or .jsonl files of questions with their answers, up to 5 MB each. A PDF or a web link cannot be read. This works without a model.'),
        files.length
          ? [
              h('p', { class: 'label' }, files.length === 1 ? 'The file of this eval set' : `The ${files.length} files of this eval set`),
              h('ul', { class: 'adding-files' }, files.map((file) => setFileItem(file, off))),
              h('p', { class: 'muted' }, 'Every file listed here is read. Examples that are already in the set are not added again. Remove a file you do not want.'),
            ]
          : null,
        doing?.area === 'adding' ? h('p', { class: 'loading', role: 'status' }, doing.say) : null,
        said.adding ? h('p', { class: 'error', role: 'alert' }, said.adding) : null,
        h(
          'div',
          { class: 'adding-row' },
          StudioKit.filePicker(files.length ? 'Choose another file' : 'Choose a file', 'set', { multiple: true, disabled: off, fid: 'adding:file', onFiles: addFiles }),
          files.length
            ? h(
                'button',
                { type: 'button', class: 'btn btn-primary', disabled: off, 'data-fid': 'adding:import', onclick: importFile },
                files.length === 1 ? 'Add the examples from this file' : `Add the examples from these ${files.length} files`,
              )
            : null,
        ),
      ),
    ),
    jobLine(),
  ];
}

// ---- studio: policy

// The sentence for a lesson that is not in the engine yet, so the engine has no words for it.
function ruleWords(rule) {
  const edits = Object.entries(rule.edits);
  const action = edits.length ? `Set ${edits.map(([name, value]) => `${facetLabel(name)} to ${value}`).join(' and ')} on` : 'Leave out';
  const when = rule.when.map((term) => (term.facet === 'mentions' ? `it mentions ${term.values.join(' or ')}` : termWords(term)));
  return `${action} every answer where ${when.join(' and ')}`;
}

const lessonOrigin = (rule) => state.studio.view?.brief.find((entry) => entry.source === `rule:${rule.id}`)?.note ?? null;

// A waiting lesson lives in the plan, so it is retired by saving the plan without it.
async function dropWaiting(id) {
  const { plan } = state.studio.view;
  await studioRun('waiting', 'Retiring…', async () => {
    await studioVisit.plan({ ...plan, waiting: plan.waiting.filter((lesson) => lesson.rule.id !== id) });
    state.studio.dropping = null;
    toast('Retired the waiting lesson.');
  });
  if (focusMark() !== null) return;
  const next = state.studio.view?.plan?.waiting[0];
  focusFid(next ? `waiting:${next.rule.id}` : 'tab:policy');
}

function waitingItem(lesson) {
  const { dropping, doing, view } = state.studio;
  const { id } = lesson.rule;
  const ask = () => {
    state.studio.dropping = id;
    render();
    focusFid(`waiting:yes:${id}`);
  };
  const cancel = () => {
    state.studio.dropping = null;
    render();
    focusFid(`waiting:${id}`);
  };
  return h(
    'li',
    { class: 'rule' },
    h('div', { class: 'rule-head' }, h('p', { class: 'rule-say' }, sentence(ruleWords(lesson.rule))), lessonKind(lesson.rule)),
    h('p', { class: 'muted' }, 'No example matches it yet, so it changes nothing. It starts to apply when the first example matches.'),
    checkLine(checkOf(lesson.rule)),
    noteQuote(lesson.note),
    dropping === id
      ? h(
          'div',
          { class: 'confirm', role: 'group', 'aria-label': 'Retire this lesson' },
          h('p', null, 'Retire this lesson? The model is no longer told about it.'),
          h(
            'button',
            { type: 'button', class: 'btn btn-primary', disabled: Boolean(doing), 'data-fid': `waiting:yes:${id}`, onclick: () => dropWaiting(id) },
            doing?.area === 'waiting' ? 'Retiring…' : 'Retire the lesson',
          ),
          h('button', { type: 'button', class: 'btn', disabled: Boolean(doing), onclick: cancel }, 'Cancel'),
        )
      : [
          h('button', { type: 'button', class: 'btn', disabled: Boolean(doing) || Boolean(view.proposal), 'data-fid': `waiting:${id}`, onclick: ask }, 'Retire'),
          // The plan cannot change while a proposal made from it waits.
          view.proposal ? h('p', { class: 'muted' }, 'Apply or discard the open proposal first. Then you can retire this lesson.') : null,
        ],
  );
}

function waitingLessons() {
  const { view, said } = state.studio;
  const waiting = view?.plan?.waiting ?? [];
  return block(
    `Waiting lessons (${waiting.length})`,
    waiting.length ? h('ul', { class: 'rules' }, waiting.map(waitingItem)) : h('p', { class: 'muted' }, 'No lesson is waiting.'),
    said.waiting ? h('p', { class: 'error', role: 'alert' }, said.waiting) : null,
  );
}

// ---- studio: what the model remembers

const ORIGIN_CHARS = 240;

// Forgetting has no undo, so the page asks first. When the server does not forget the line, the question
// stays open with the server's sentence under the list. The focus then goes to the line that took its place.
async function forgetRemembered(id) {
  const at = (state.studio.view?.prefs ?? []).findIndex((pref) => pref.id === id);
  await studioRun('prefs', 'Removing…', async () => {
    // "Removed the line." from the removal before this one must not stand beside what this one says.
    els.toast.hidden = true;
    try {
      await studioVisit.forget(id);
    } catch (error) {
      // A refusal often means this page is behind, for example when the set was replaced in another window.
      // With no answer the server may have forgotten the line all the same. A read that fails here is asked
      // again, so the page comes to show the list the server has.
      await studioVisit.reread();
      throw error;
    }
    state.studio.forgetting = null;
    toast('Removed the line.');
  });
  if (focusMark() !== null) return;
  const left = state.studio.view?.prefs ?? [];
  const next = left[Math.min(at, left.length - 1)];
  focusFid(next ? `remember:${next.id}` : 'tab:policy');
}

// The first characters of the instruction a line came from. A character of two code units is never cut in half.
function originWords(text) {
  const points = [...text.trim()];
  return points.length > ORIGIN_CHARS ? `${points.slice(0, ORIGIN_CHARS).join('')}…` : points.join('');
}

function rememberedItem(pref) {
  const { forgetting, doing } = state.studio;
  const { id } = pref;
  const words = originWords(pref.text);
  const ask = () => {
    state.studio.forgetting = id;
    render();
    focusFid(`remember:yes:${id}`);
  };
  const cancel = () => {
    state.studio.forgetting = null;
    render();
    focusFid(`remember:${id}`);
  };
  return h(
    'li',
    { class: 'rule' },
    h('p', { class: 'rule-say' }, pref.say),
    words ? h('p', { class: 'muted' }, 'From your instruction ', h('q', null, words)) : null,
    pref.told
      ? null
      : h('p', { class: 'warn' }, 'The model is not told this now, because what it is told is full. Retire a lesson you no longer need to make room.'),
    forgetting === id
      ? h(
          'div',
          { class: 'confirm', role: 'group', 'aria-label': 'Remove this line' },
          h('p', null, 'Remove this line? There is no undo.'),
          h(
            'button',
            { type: 'button', class: 'btn btn-primary', disabled: Boolean(doing), 'data-fid': `remember:yes:${id}`, onclick: () => forgetRemembered(id) },
            doing?.area === 'prefs' ? 'Removing…' : 'Remove the line',
          ),
          h('button', { type: 'button', class: 'btn', disabled: Boolean(doing), 'data-fid': `remember:no:${id}`, onclick: cancel }, 'Cancel'),
        )
      : h('button', { type: 'button', class: 'btn', disabled: Boolean(doing), 'data-fid': `remember:${id}`, onclick: ask }, 'Remove'),
  );
}

// The lines the stream calls "The model remembers". A lesson comes from a judgement applied to similar
// examples. These come from what the expert typed into the instruction box.
function rememberedBlock() {
  const { view, said } = state.studio;
  // Before the first read the page does not know what the model remembers, so it names no count. A read
  // that failed is asked again, so the list is still on its way.
  if (!view) return block('The model remembers', h('p', { class: 'loading', role: 'status' }, 'Loading what the model remembers…'));
  const failed = said.prefs ? h('p', { class: 'error', role: 'alert' }, said.prefs) : null;
  // A studio started before this page was written sends no list. That is not a list with nothing in it.
  // A question that was open when such a view came can still end in a refusal, which is said here too.
  if (!view.prefs) return block('The model remembers', h('p', { class: 'warn' }, 'This studio is older than the page. It cannot show the full list here. Restart the studio and reload this page.'), failed);
  const { prefs } = view;
  // The server lists the newest wishes only. A piece of work keeps what the model was told when it started,
  // and what it is told has a ceiling. The sentences promise no more than that.
  return block(
    `The model remembers (${prefs.length})`,
    h(
      'p',
      { class: 'muted' },
      prefs.length
        ? 'The newest lasting wishes the model took from your instructions. The model is told each line each time it starts to write or rewrite examples, unless the line says it is not told.'
        : 'Nothing yet. When an instruction about one example or the whole set states a lasting wish, the model may keep it. The newest ones are listed here. The model is told a listed wish each time it starts to write or rewrite examples, as long as there is room for it. A request for new examples adds none.',
    ),
    prefs.length ? h('ul', { class: 'rules' }, prefs.map(rememberedItem)) : null,
    failed,
  );
}

function briefSource(source) {
  if (source === 'plan') return 'From the plan';
  if (source === 'waiting') return 'A waiting lesson';
  if (source.startsWith('rule:')) return 'A lesson';
  if (source.startsWith('pref:')) return 'Remembered from your instruction';
  return source.startsWith('check:') ? 'A question the model asks of every answer' : '';
}

function briefBlock() {
  const brief = state.studio.view?.brief ?? [];
  const size = brief.map((line) => line.say).join('\n').length;
  const number = (value) => value.toLocaleString('en-US');
  return block(
    'What the model is told',
    h('p', { class: 'muted' }, 'These lines go to the model each time it writes or rewrites examples.'),
    h(
      'p',
      { class: 'brief-size' },
      h('progress', { class: 'brief-meter', max: String(BRIEF_CHARS), value: String(Math.min(size, BRIEF_CHARS)), 'aria-hidden': 'true' }),
      `${number(size)} of ${number(BRIEF_CHARS)} characters`,
    ),
    size > BRIEF_CHARS * 0.9 ? h('p', { class: 'warn' }, 'This is nearly full. Retire a lesson you no longer need to make room.') : null,
    brief.length
      ? h(
          'ol',
          { class: 'brief' },
          brief.map((line) =>
            h(
              'li',
              null,
              h('p', null, readable(line.say)),
              h('p', { class: 'muted brief-from' }, briefSource(line.source), line.note ? [', from your note ', h('q', null, line.note.text)] : null),
            ),
          ),
        )
      : h('p', { class: 'muted' }, 'Nothing yet.'),
  );
}

// ---- render, tabs, boot

const SCREENS = table({ review: reviewScreen, dataset: datasetScreen, policy: policyScreen });

function render() {
  keepFocus(() => {
    fill(els.top, header());
    // On a studio project a new version arrives as a landing of the stream, never as a bare re-mine.
    const rebase = STUDIO ? null : (state.head?.rebase ?? null);
    const strip = unsettledStrip();
    els.banner.hidden = !rebase && !strip;
    fill(els.banner, strip, rebase ? rebaseBanner(rebase) : null);
    // The stream keeps its elements from one draw to the next, so what is typed in it is never drawn over.
    if (state.head && state.tab === 'stream') stream.show(els.main);
    else if (state.head) fill(els.main, h('h1', { class: 'sr-only' }, TABS[state.tab]), SCREENS[state.tab]());
    else fill(els.main, loadable(state.boot, { loading: 'Opening the workbench…', retry: boot, ready: () => null }));
    renderDrawer();
  });
}

async function reloadHead() {
  try {
    const view = await api.state();
    if (state.head && view.seq < state.head.seq) return false;
    adopt(view);
    return true;
  } catch {
    return false;
  }
}

// After a change is recorded, everything on screen is read again. The answer says whether the
// workbench reported a new problem, such as a hand-off it could not write.
async function refresh() {
  refreshing += 1;
  try {
    const before = state.head.problems;
    const jobs = [reloadHead(), load(state.policy, api.policy)];
    const batch = state.review.batch.data;
    if (batch) jobs.push(refreshCards(batch));
    const { drawer } = state;
    if (drawer) jobs.push(load(drawer.card, () => api.card(drawer.key)));
    if (state.tab === 'dataset') jobs.push(loadItems(), load(state.versions, api.versions));
    if (state.tab === 'policy') jobs.push(STUDIO ? null : load(state.handoff, api.handoff), load(state.versions, api.versions));
    if (STUDIO) jobs.push(loadStudio(), stream.reload());
    const [fresh] = await Promise.all(jobs);
    return fresh ? { unknown: false, problems: added(before, state.head.problems) } : { unknown: true, problems: [] };
  } finally {
    refreshing -= 1;
  }
}

async function sync() {
  await refresh();
  redraw();
}

function enter({ fresh = false } = {}) {
  const jobs = [load(state.policy, api.policy)];
  if (!fresh) jobs.push(reloadHead());
  if (state.tab === 'review' && (fresh || state.review.batch.status === 'idle')) loadBatch();
  if (state.tab === 'dataset') jobs.push(loadItems(), load(state.versions, api.versions));
  if (state.tab === 'policy') jobs.push(STUDIO ? null : load(state.handoff, api.handoff), load(state.versions, api.versions));
  if (STUDIO) jobs.push(loadStudio(), stream.reload());
  Promise.all(jobs).then(render);
}

function showTab(tab) {
  if (!(tab in TABS)) return;
  if (tab !== state.tab) window.scrollTo(0, 0);
  state.tab = tab;
  if (location.hash !== `#${tab}`) history.replaceState(null, '', `#${tab}`);
  if (state.head) enter();
  render();
}

async function boot() {
  const pending = load(state.boot, api.state);
  render();
  await pending;
  if (state.boot.status === 'ready') adopt(state.boot.data);
  render();
  if (state.boot.status === 'ready') enter({ fresh: true });
}

async function catchUp() {
  if (!(await reloadHead())) {
    toast('Could not load the latest. Check that the workbench is still running, then try again.');
    return;
  }
  await sync();
  toast('Loaded the latest. Anything you typed is still in its box, and a call that was not saved is still marked.');
}

function onKey(event) {
  if (state.tab === 'stream') {
    if (!event.defaultPrevented && !els.drawer.open && !els.panel.open) stream.key(event);
    return;
  }
  if (event.defaultPrevented || event.metaKey || event.ctrlKey || event.altKey) return;
  if (state.tab !== 'review' || els.drawer.open || els.panel.open) return;
  if (event.target instanceof Element && event.target.closest('input, textarea, select, [contenteditable]')) return;
  const cards = state.review.batch.data?.cards ?? [];
  if (event.key === 'n') {
    nextFive({ key: true });
  } else if (event.key === 'j' || event.key === 'k') {
    const next = state.review.open + (event.key === 'j' ? 1 : -1);
    if (next >= 0 && next < cards.length) openCard(next, { focus: true });
  } else {
    return;
  }
  event.preventDefault();
}

function closedLayer(dialog) {
  const at = layers.indexOf(dialog);
  if (at !== -1) layers.splice(at, 1);
}

els.drawer.addEventListener('close', () => {
  closedLayer(els.drawer);
  const from = state.drawer?.from;
  state.drawer = null;
  fill(els.drawer);
  if (from && document.activeElement === document.body) focusFid(from);
});
els.drawer.addEventListener('click', (event) => {
  if (event.target === els.drawer) els.drawer.close();
});
els.panel.addEventListener('close', () => {
  closedLayer(els.panel);
  state.panel = null;
  fill(els.panel);
});
document.addEventListener('keydown', onKey);
window.addEventListener('hashchange', () => showTab(location.hash.slice(1)));
new ResizeObserver(() => {
  document.documentElement.style.setProperty('--header-h', `${els.top.offsetHeight}px`);
}).observe(els.top);

if (location.hash.slice(1) in TABS) state.tab = location.hash.slice(1);
boot();
