'use strict';

// ---- Small helpers ----

const $ = id => document.getElementById(id);

// Builds an element. Text is always added as text, never as HTML, because titles, diffs and reviews come from
// language models and other people.
function h(tag, props = {}, ...children) {
    const el = document.createElement(tag);
    for (const [key, value] of Object.entries(props)) {
        if (value == null || value === false) continue;
        if (key.startsWith('on')) el.addEventListener(key.slice(2), value);
        else if (key === 'class') el.className = value;
        else if (key === 'style') el.style.cssText = value;        // the browser takes no styles that stand in the HTML, see CONTENT_POLICY in app.py
        else el.setAttribute(key, value === true ? '' : value);
    }
    el.append(...children.flat(3).filter(c => c != null && c !== false));
    return el;
}

const ICONS = {
    wait: 'M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM10 6.200V10l2.600 1.600',
    work: 'M10 3a7 7 0 1 1-7 7',
    ask: 'M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM10 6.500v4.200M10 13.400v.1',
    bad: 'M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM7.700 7.700l4.600 4.600M12.300 7.700l-4.600 4.600',
    good: 'M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM7 10.200l2.100 2.100L13.200 8',
    close: 'M5.500 5.500l9 9M14.500 5.500l-9 9',
};
function icon(name) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg'), path = document.createElementNS(svg.namespaceURI, 'path');
    svg.setAttribute('viewBox', '0 0 20 20');
    svg.setAttribute('class', 'icon');
    svg.setAttribute('aria-hidden', 'true');
    path.setAttribute('d', ICONS[name]);
    svg.append(path);
    return svg;
}
// Grey shapes in the place of content that is still on its way.
const bones = (n = 5) => h('div', { class: 'bones', 'aria-hidden': 'true' }, Array.from({ length: n }, () => h('i')));

// Only web addresses become links. A stored "javascript:" address stays plain text.
function link(url, text) {
    return /^https?:\/\//.test(url || '') ? h('a', { href: url, target: '_blank', rel: 'noopener noreferrer' }, text || url) : h('span', {}, text || url || '');
}

let token = localStorage.getItem('mcp_auth_token');

async function api(path, options = {}) {
    const response = await fetch('/api' + path, {
        ...options,
        body: options.body && JSON.stringify(options.body),
        headers: { Authorization: `Bearer ${token}`, ...(options.body && { 'Content-Type': 'application/json' }) },
    });
    if (response.status === 401 || response.status === 403) {
        signOut();
        throw new Error('The token is not valid any more.');
    }
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
        const detail = Array.isArray(data.detail) ? data.detail.map(d => d.msg).join(', ') : data.detail;
        throw new Error(detail || `The server answered with ${response.status}.`);
    }
    return data;
}
const post = (path, body = {}) => api(path, { method: 'POST', body });

let toastTimer;
function toast(text, bad = false) {
    const box = $('toast');
    // Shown again each time, so it is always above an open task or form.
    if (box.matches(':popover-open')) box.hidePopover();
    box.textContent = text;
    box.className = `toast${bad ? ' bad' : ''}`;
    box.showPopover();
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => box.hidePopover(), Math.max(bad ? 8000 : 4000, text.length * 65));     // long enough to read it
}

// Runs an action behind a button: no double clicks, and errors are shown.
function run(action, done) {
    return async event => {
        const button = event.currentTarget;
        button.disabled = true;
        // Only a slow answer shows that it is working, so quick ones do not flicker.
        const slow = setTimeout(() => button.setAttribute('aria-busy', 'true'), 250);
        try {
            await action();
            if (done) toast(done);
        } catch (e) {
            toast(e.message, true);
        } finally {
            clearTimeout(slow);
            button.removeAttribute('aria-busy');
            button.disabled = false;
        }
    };
}

function ago(time) {
    const seconds = Math.max(0, (Date.now() - new Date(time)) / 1000);
    if (seconds < 60) return 'just now';
    if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`;
    if (seconds < 86400) return `${Math.floor(seconds / 3600)} h ago`;
    return new Date(time).toLocaleDateString();
}
const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
const shortModel = id => id.slice(id.indexOf('/') + 1).split('/').pop().replace(/:free$/, '');

// ---- What the words mean ----

const BAYS = [
    ['Waiting', ['ready', 'blocked', 'waiting_quota'], 'Nothing is waiting.'],
    ['Working', ['in_progress'], 'Nobody is working on a task.'],
    ['Needs you', ['pending', 'failed', 'tests_failed', 'stalled'], 'Nothing needs you.'],
    ['Finished', ['done', 'cancelled'], 'Finished tasks appear here.'],
];
const STATUS = {
    ready: 'Ready to start', blocked: 'Waits for other tasks', waiting_quota: 'Waits for free quota', in_progress: 'In progress',
    pending: 'Needs your decision', failed: 'Failed', tests_failed: 'Not good enough yet', stalled: 'No sign of life',
    done: 'Done', cancelled: 'Cancelled',
};
const SIGN = { in_progress: 'work', pending: 'ask', failed: 'bad', tests_failed: 'bad', stalled: 'bad', cancelled: 'bad', done: 'good' };
const DEVELOPER = {
    frontend: 'frontend', ui: 'frontend', css: 'frontend', html: 'frontend', design: 'frontend', backend: 'backend', api: 'backend', server: 'backend',
    database: 'database', db: 'database', sql: 'database', migration: 'database', cloud: 'cloud', infra: 'cloud', devops: 'cloud', ci: 'cloud', deployment: 'cloud',
    docs: 'docs', documentation: 'docs', writing: 'docs', testing: 'tester', tests: 'tester', test: 'tester', qa: 'tester',
};
const developer = category => DEVELOPER[(category || '').toLowerCase()] || 'general';

// ---- State ----

let board = null;
let roles = [];
let project = localStorage.getItem('project') || '';
let view = localStorage.getItem('view') || 'bays';
let openTask = null;
let listening = 0;

const visible = () => board.tasks.filter(t => !project || t.project_id === project);

// ---- Board ----

// Who is busy, and only the number of the others: a list of free roles says nothing.
function crew() {
    const busy = roles.map(role => [role, board.at_work.filter(w => w.role === role.key)]).filter(([, work]) => work.length), free = roles.length - busy.length;
    return h('section', { class: 'crew', 'aria-label': 'The team right now' },
        h('ul', {}, busy.map(([role, work]) => {
            const task = board.tasks.find(t => t.id === work[0].task_id);
            return h('li', { 'data-dev': role.key, title: role.job }, h('i', { class: 'dot' }), h('span', {}, h('strong', {}, role.title), ` ${shortModel(work[0].model)}`,
                task && ` on #${task.id}`, work.length > 1 && ` and ${work.length - 1} more`));
        })),
        h('span', {}, busy.length ? `${free} more are free` : `All ${roles.length} team members are free`, !board.swarm_enabled && '. The team is switched off'));
}

const later = t => t.start_at && new Date(t.start_at) > new Date();
const clock = time => new Date(time).toLocaleString([], { weekday: 'short', hour: '2-digit', minute: '2-digit' });

function strip(t) {
    const working = t.status === 'in_progress';
    const open = t.dependencies.filter(id => {
        const parent = board.tasks.find(x => x.id === id);
        return parent && parent.status !== 'done';
    });
    let line = STATUS[t.status] || t.status;
    if (working && board.latest[t.id]) line = board.latest[t.id].message;
    if (t.status === 'ready' && later(t)) line = `Starts ${clock(t.start_at)}`;
    if (t.status === 'blocked' && open.length) line = `Waits for ${open.map(id => '#' + id).join(', ')}`;
    return h('li', {},
        h('button', { class: `strip ${t.status}`, 'data-dev': developer(t.category), 'data-task': t.id, style: `--name:task-${t.id}`, onclick: () => showTask(t.id) },
            h('span', { class: 'title' }, t.title),
            h('span', { class: 'now' }, icon(SIGN[t.status] || 'wait'), h('span', {}, line)),
            h('span', { class: 'meta' }, h('i', { class: 'dot' }), `#${t.id}`, h('time', {}, ago(t.updated_at || t.created_at)))));
}

// Tasks from left to right in the order they have to happen, with a line to each task that waits for them.
function map(tasks) {
    const byId = new Map(tasks.map(t => [t.id, t])), depth = new Map();
    const level = (t, seen = new Set()) => {
        if (depth.has(t.id)) return depth.get(t.id);
        if (seen.has(t.id)) return 0;
        seen.add(t.id);
        const value = Math.max(-1, ...t.dependencies.filter(id => byId.has(id)).map(id => level(byId.get(id), seen))) + 1;
        depth.set(t.id, value);
        return value;
    };
    const rows = [], at = new Map(), W = 250, H = 66;
    for (const t of tasks) {
        const x = level(t);
        rows[x] = (rows[x] || 0) + 1;
        at.set(t.id, [x * W, (rows[x] - 1) * H]);
    }
    const width = rows.length * W, height = Math.max(1, ...rows) * H;
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('width', width);
    svg.setAttribute('height', height);
    svg.setAttribute('aria-hidden', 'true');
    for (const t of tasks) for (const id of t.dependencies.filter(id => at.has(id))) {
        const [a, b] = at.get(id), [c, d] = at.get(t.id), y1 = b + 25, y2 = d + 25;
        const path = document.createElementNS(svg.namespaceURI, 'path');
        path.setAttribute('d', `M${a + 200} ${y1}C${a + 226} ${y1} ${c - 26} ${y2} ${c} ${y2}`);
        if (byId.get(id).status === 'done') path.setAttribute('class', 'open');
        svg.append(path);
    }
    return h('div', { class: 'map', tabindex: 0, role: 'region', 'aria-label': 'Order of the tasks' }, h('div', { style: `width:${width}px;height:${height}px` }, svg,
        tasks.map(t => h('button', {
            class: `node ${t.status}`, 'data-task': t.id, style: `left:${at.get(t.id)[0]}px;top:${at.get(t.id)[1]}px`,
            title: t.title, onclick: () => showTask(t.id),
        }, h('b', {}, `#${t.id} ${t.title}`), h('span', {}, STATUS[t.status] || t.status)))));
}

function drawBoard() {
    const projects = [...new Set([...board.tasks, ...board.plans].map(t => t.project_id))].sort();
    if (project && !projects.includes(project)) project = '';
    const tasks = visible(), stopped = tasks.some(t => ['failed', 'tests_failed', 'stalled'].includes(t.status));
    const setView = name => () => { view = name; localStorage.setItem('view', name); draw(); };

    const parts = [
        h('div', { class: 'heading' }, h('h2', {}, 'Board'), h('div', { class: 'tools' },
            stopped && h('button', { class: 'quiet', onclick: run(() => post('/tasks/retry_failed'), 'Stopped tasks are back in the queue.') }, 'Retry stopped tasks'),
            h('button', { onclick: taskForm }, 'Add one task'),
            h('button', { class: 'primary', onclick: newPlan }, 'Plan a feature'))),
        crew(),
        h('div', { class: 'tools bar' },
            h('div', { class: 'choice', role: 'group', 'aria-label': 'View' },
                h('button', { 'aria-pressed': String(view === 'bays'), onclick: setView('bays') }, 'Columns'),
                h('button', { 'aria-pressed': String(view === 'map'), onclick: setView('map') }, 'Order')),
            projects.length > 1 && h('select', { 'aria-label': 'Project', onchange: e => { project = e.target.value; localStorage.setItem('project', project); draw(); } },
                h('option', { value: '' }, 'All projects'), projects.map(p => h('option', { value: p, selected: p === project }, p))),
            h('span', { class: 'gap' }),
            h('label', { class: 'check' },
                h('input', { type: 'checkbox', checked: board.auto_merge, onchange: async e => {
                    try { await post('/swarm/auto_merge', { enabled: e.target.checked }); } catch (error) { toast(error.message, true); }
                } }), 'Merge approved work without asking me')),
        openPlans(board.plans.filter(p => !project || p.project_id === project)),
        togetherBoxes(tasks),
        repeatList(board.repeats.filter(r => !project || r.project_id === project)),
    ];
    if (!tasks.length && !board.plans.length) {
        parts.push(h('div', { class: 'empty' }, h('h2', {}, 'Give the team its first job'),
            h('p', {}, 'Describe a feature and name a GitHub repository. The project head splits it into tasks, the developers write and test the code, and a reviewer checks it before it is merged.'),
            h('button', { class: 'primary', onclick: newPlan }, 'Plan a feature')));
    } else if (view === 'map') {
        parts.push(map(tasks.filter(t => t.status !== 'cancelled')));
    } else {
        parts.push(h('div', { class: 'bays' }, BAYS.map(([name, statuses, empty]) => {
            const mine = tasks.filter(t => statuses.includes(t.status));
            if (name === 'Finished') mine.sort((a, b) => new Date(b.updated_at) - new Date(a.updated_at));
            return h('section', { class: `bay${name === 'Needs you' && mine.length ? ' calls' : ''}` },
                h('h2', {}, name, ' ', mine.length > 0 && h('span', {}, mine.length)),
                mine.length ? h('ul', {}, mine.slice(0, 40).map(strip)) : h('p', {}, empty),
                mine.length > 40 && h('p', {}, `And ${mine.length - 40} more.`));
        })));
    }
    return parts;
}

// Finished changes of one repository that wait for you. Each was tested alone, and here all of them at once.
function togetherBoxes(tasks) {
    const repos = [...new Set([...tasks.filter(t => t.status === 'pending' && t.repo_url && /\/pull\/\d+$/.test(t.pr_url || '')).map(t => t.repo_url)])];
    return repos.map(repo => {
        const waiting = tasks.filter(t => t.status === 'pending' && t.repo_url === repo && /\/pull\/\d+$/.test(t.pr_url || ''));
        const found = board.together.find(r => r.repo_url.toLowerCase() === repo.toLowerCase()), name = repo.split('/').pop();
        if (waiting.length < 2 && !found) return null;
        const list = ids => ids.map(id => `#${id}`).join(', '), test = (text, main) => h('button', { class: main ? 'primary' : '', 'data-focus': 'together', onclick: run(() => post('/together', { repo_url: repo })) }, text);
        const broken = Object.entries(found?.breaks || {});
        return h('section', { class: 'notice', 'aria-label': `Finished changes in ${name}` },
            h('h2', {}, `${plural(waiting.length, 'finished change')} in ${name}`),
            h('div', { role: 'status' }, !found ? h('p', {}, 'Each one was tested alone. Test them together to see whether they also fit each other.')
                : found.state === 'testing' ? h('p', {}, 'Testing them together. This can take some minutes, and you can leave this page.')
                : found.state === 'failed' ? h('p', {}, `The test did not work: ${found.error}`)
                : [found.fits.length > 0 ? h('p', {}, `${list(found.fits)} passed all tests${found.fits.length > 1 ? ' together' : ''}.`) : h('p', {}, 'None of them passed on the newest code.'),
                    broken.length > 0 && h('ul', {}, broken.map(([id, why]) => h('li', {}, h('button', { class: 'text', onclick: () => showTask(Number(id)) }, `#${id}`), ` ${why}`)))]),
            found?.state !== 'testing' && h('div', { class: 'tools' },
                found?.state === 'done' && found.fits.length > 0 && h('button', { class: 'primary', 'data-focus': 'merge-together', onclick: run(async () => {
                    if (!confirm(`Merge ${list(found.fits)} into ${name}?`)) return;
                    toast((await post('/together/merge', { repo_url: repo })).message);
                }) }, `Merge ${list(found.fits)}`),
                test(found ? 'Test again' : 'Test them together', !found)));
    });
}

function repeatList(repeats) {
    return repeats.length > 0 && h('section', { class: 'notice' }, h('h2', {}, 'Jobs that repeat'),
        h('ul', {}, repeats.map(r => h('li', {}, h('span', {}, h('b', {}, r.title), ` ${r.days === 1 ? 'Every night' : 'Every week'}, next on ${clock(r.next_at)}`),
            h('button', { class: 'quiet', 'aria-label': `Stop: ${r.title}`, onclick: run(async () => {
                if (!confirm(`Stop “${r.title}”? Tasks that were already created stay.`)) return;
                await api(`/repeats/${r.id}`, { method: 'DELETE' });
            }, 'The job does not repeat any more.') }, 'Stop')))));
}

// ---- One task ----

function diffView(text) {
    return h('pre', { class: 'diff', tabindex: 0 }, text.split('\n').map(line => {
        const kind = /^(\+\+\+|---)/.test(line) ? 'file' : line[0] === '+' ? 'add' : line[0] === '-' ? 'del' : line.startsWith('@@') ? 'at' : '';
        return h('span', { class: kind }, line + '\n');
    }));
}

// The address names the open task, so it can be linked and survives a reload. It is replaced and not added
// to the history: Back leaves the page and does not walk through every task that was looked at.
const taskInAddress = () => place()[0] === 'task' && /^\d{1,9}$/.test(place()[1] || '') ? Number(place()[1]) : null;

async function showTask(id) {
    openTask = id;
    history.replaceState(null, '', `#task/${id}`);
    const known = board.tasks.find(t => t.id === id), drawer = $('drawer');
    if (known && !(drawer.open && drawer.dataset.id === String(id))) {
        // The title is known already, so the task opens at once and the rest follows.
        drawer.dataset.id = id;
        drawer.dataset.loading = '';
        drawer.replaceChildren(taskHead(known), bones());
        drawer.scrollTop = 0;
        if (!drawer.open) drawer.showModal();
    }
    await drawTask();
}
const taskHead = t => h('header', {}, h('h2', { id: 'drawer-title' }, h('span', {}, `#${t.id}`), ` ${t.title}`),
    h('button', { class: 'quiet close', 'data-focus': 'close', 'aria-label': 'Close', onclick: () => $('drawer').close() }, icon('close')));

function closeTask() {
    openTask = null;
    $('drawer').close();
    if (place()[0] === 'task') history.replaceState(null, '', '#board');
}

// Opens or closes the task after the address changed.
async function followAddress() {
    const id = taskInAddress();
    if (id === null) closeTask(); else await showTask(id);
}

async function drawTask() {
    const id = openTask;
    if (id === null) return;
    let data;
    try { data = await api(`/tasks/${id}`); } catch (e) {
        if (openTask !== id) return;
        toast(e.message, true);
        // A task that is already on the screen stays there. Another one must not stay under the wrong address.
        if (!$('drawer').open || $('drawer').dataset.id !== String(id) || 'loading' in $('drawer').dataset) closeTask();
        return;
    }
    if (openTask !== id) return;
    const { task: t, events, parents, children, calls } = data, drawer = $('drawer');
    const opened = new Set([...drawer.querySelectorAll('details[open]')].map(d => d.dataset.id));
    const keep = drawer.open && drawer.dataset.id === String(id), scroll = drawer.scrollTop;
    const focus = keep && document.activeElement?.dataset?.focus;

    const act = (name, text, done, main) => h('button', { class: main ? 'primary' : '', 'data-focus': name, onclick: run(async () => {
        const answer = await post(`/tasks/${id}/${name}`);
        await drawTask();
        toast(answer.message || done);
    }) }, text);
    const finished = ['done', 'cancelled'].includes(t.status), stopped = ['failed', 'tests_failed', 'stalled', 'waiting_quota', 'pending'].includes(t.status);
    const related = (title, list) => list.length > 0 && h('div', {}, h('h3', {}, title), h('ul', { class: 'related' }, list.map(x =>
        h('li', {}, h('button', { class: 'text', onclick: () => showTask(x.id) }, `#${x.id} ${x.title}`), ` ${STATUS[x.status] || x.status}`))));
    const tokens = calls.reduce((sum, c) => sum + c.prompt_tokens + c.completion_tokens, 0);
    const wish = t.repo_url && ['pending', 'failed', 'tests_failed', 'stalled'].includes(t.status) && wishFor(t);

    drawer.dataset.id = id;
    delete drawer.dataset.loading;
    drawer.replaceChildren(...[
        taskHead(t),
        h('p', { class: 'facts' }, h('span', { class: `state ${t.status}` }, STATUS[t.status] || t.status, t.assigned_tool && t.status === 'in_progress' && `, with ${t.assigned_tool === 'swarm' ? 'the team' : t.assigned_tool}`),
            h('span', { 'data-dev': developer(t.category) }, h('i', { class: 'dot' }), roleTitle(developer(t.category)))),
        ['ready', 'blocked'].includes(t.status) && later(t) && h('p', {}, `The team does not begin before ${clock(t.start_at)}.`),
        stopped && t.result_summary && h('p', { class: 'reason' }, t.result_summary.slice(0, 1200)),
        h('div', { class: 'tools' },
            t.status === 'pending' && t.pr_url && act('merge', 'Merge it', 'Merged.', true),
            wish && h('button', { 'data-focus': 'wish', 'aria-expanded': String(!wish.hidden), onclick: e => {
                wish.hidden = !wish.hidden;
                e.target.setAttribute('aria-expanded', String(!wish.hidden));
                if (!wish.hidden) wish.querySelector('textarea').focus();
            } }, 'Ask for a change'),
            ['ready', 'blocked'].includes(t.status) && later(t) && act('now', 'Start now', t.status === 'ready' ? 'It can start now.' : 'It starts as soon as the tasks before it are done.'),
            (stopped || t.status === 'cancelled') && act('retry', 'Let the team try again', 'Back in the queue.', !t.pr_url),
            !finished && !(t.status === 'pending' && t.pr_url) && act('done', 'Mark as done', 'Marked as done.'),      // a merge on GitHub is noticed anyway
            !finished && act('cancel', 'Cancel task', 'Cancelled.'),
            t.pr_url && link(t.pr_url, 'Pull request'),
            t.plan_id && h('a', { href: `#plan/${t.plan_id}`, onclick: () => drawer.close() }, 'The plan it came from')),
        wish,
        (t.brief || t.description) && h('div', {}, h('h3', {}, 'What to do'), h('p', { class: 'long' }, t.brief || t.description)),
        t.brief && t.description && h('details', { 'data-id': 'request', open: opened.has('request') || null }, h('summary', { 'data-focus': 'request' }, 'The complete request'), h('p', { class: 'long' }, t.description)),
        t.acceptance_criteria && h('div', {}, h('h3', {}, 'Done when'), h('p', { class: 'long' }, t.acceptance_criteria)),
        related('Builds on', parents), related('Needed by', children),
        h('h3', {}, 'What happened'),
        h('ol', { class: 'story' }, events.map(e => h('li', { class: e.kind },
            e.kind === 'request' ? [h('p', {}, e.message, ' ', h('time', { datetime: e.created_at }, ago(e.created_at))), h('p', { class: 'long said' }, e.detail)]
            : e.detail
                ? h('details', { 'data-id': e.id, open: opened.has(String(e.id)) || null },
                    h('summary', { 'data-focus': `e${e.id}` }, e.message, ' ', h('time', { datetime: e.created_at }, ago(e.created_at))),
                    e.kind === 'code' && e.detail.includes('@@') ? diffView(e.detail) : h('pre', { tabindex: 0 }, e.detail))
                : h('p', {}, e.message, ' ', h('time', { datetime: e.created_at }, ago(e.created_at)))))),
        calls.length > 0 && h('details', { 'data-id': 'calls', open: opened.has('calls') || null },
            h('summary', { 'data-focus': 'calls' }, `${plural(calls.length, 'model call')}, ${tokens.toLocaleString()} tokens`),
            h('div', { class: 'scroll', tabindex: 0 }, h('table', {},
                h('thead', {}, h('tr', {}, ['Role', 'Model', 'Tokens', 'Time', 'Result'].map(x => h('th', { scope: 'col' }, x)))),
                h('tbody', {}, calls.map(c => h('tr', {}, h('td', {}, roleTitle(c.role)), h('td', {}, `${c.provider}: ${c.model}`),
                    h('td', {}, (c.prompt_tokens + c.completion_tokens).toLocaleString()), h('td', {}, `${(c.duration_ms / 1000).toFixed(1)} s`),
                    h('td', {}, c.ok ? c.outcome || 'answered' : (c.error || 'error').slice(0, 160)))))))),
    ].filter(Boolean));
    if (!drawer.open) drawer.showModal();
    if (keep) {
        drawer.scrollTop = scroll;
        if (focus) drawer.querySelector(`[data-focus="${CSS.escape(focus)}"]`)?.focus({ preventScroll: true });
    } else drawer.scrollTop = 0;
}
const roleTitle = key => roles.find(r => r.key === key)?.title || key;

// The field for a wish is built once per task and then moved along, so an update never takes away what somebody is typing.
let wishes = null;
function wishFor(t) {
    if (wishes?.id !== t.id) {
        const { box } = messageBox('What should be different?', t.pr_url ? 'The team goes on with the same pull request. You see the new version before anything is merged.' : null, 'Send to the team', async text => {
            await post(`/tasks/${t.id}/change`, { text });
            wishes = null;
            await drawTask();
            toast('The team has it.');
        }, 'wish');
        box.hidden = true;
        wishes = { id: t.id, box };
    }
    return wishes.box;
}

// ---- Talking to the project head ----
// The page is built once per conversation and then updated in place, so an answer that arrives never
// touches what somebody is typing.

const newPlan = () => { location.hash = '#plan/new'; };
let talk = null;   // the conversation on the screen: { id, plan, root, log, notice, box, send, draft }

function planState(p) {
    if (p.thinking) return 'The project head is thinking';
    if (p.stuck) return 'The project head could not answer';
    return p.tasks ? `Draft with ${plural(p.tasks, 'task')}, waits for your approval` : 'The project head asks you something';
}

function openPlans(plans) {
    return plans.length > 0 && h('section', { class: 'open-plans' }, h('h2', {}, 'Plans you have not approved yet'),
        h('ul', {}, plans.map(p => h('li', {}, h('a', { href: `#plan/${p.id}` },
            h('b', {}, p.request), h('span', {}, `${planState(p)}. ${p.project_id}, ${ago(p.updated_at)}`))))));
}

function messageBox(label, help, button, send, id = 'say') {
    const text = h('textarea', { id, rows: 3, required: true, maxlength: 4000, 'data-focus': `${id}-text` });
    const error = h('p', { class: 'error', role: 'alert' }), go = h('button', { class: 'primary' }, button);
    const box = h('form', { class: 'say', onsubmit: async e => {
        e.preventDefault();
        if (go.disabled) return;
        go.disabled = true;
        error.textContent = '';
        try { await send(text.value.trim(), box); text.value = ''; } catch (problem) { error.textContent = problem.message; }
        go.disabled = id === 'say' && Boolean(talk?.plan?.thinking);
    }, onkeydown: e => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); box.requestSubmit(); } } },
    h('label', { for: id }, label), text, help && h('small', {}, help), error, h('div', { class: 'tools' }, go, h('small', {}, 'Ctrl + Enter sends too.')));
    return { box, go, text };
}

async function drawPlan() {
    const id = place()[1];
    if (id === 'new') return startPlan();
    let plan;
    try { plan = await api(`/plans/${Number(id)}`); } catch (e) {
        return h('div', { class: 'empty' }, h('h2', {}, 'This plan is not here any more'), h('p', {}, e.message), h('a', { href: '#board' }, 'Back to the board'));
    }
    if (talk?.id !== plan.id) {
        const say = messageBox('Your message', null, 'Send', async text => showPlan(await post(`/plans/${plan.id}/messages`, { text })));
        talk = { id: plan.id, plan: null, box: say.box, send: say.go, label: say.box.querySelector('label'),
            log: h('ol', { class: 'talk', role: 'log', 'aria-label': 'Conversation with the project head' }), notice: h('div', { role: 'status' }), draft: h('section', { class: 'draft', 'aria-label': 'Draft of the plan' }) };
        talk.root = h('div', { class: 'planning' }, h('section', { class: 'conversation' },
            h('h2', {}, 'Plan for ', plan.project_id), plan.repo_url && h('p', {}, link(plan.repo_url, plan.repo_url.replace(/^https:\/\/github\.com\//, '')),
                plan.issue && [', begins with ', link(`${plan.repo_url.replace(/(\.git)?\/?$/, '')}/issues/${plan.issue}`, `issue #${plan.issue}`)]),
            talk.log, talk.notice, talk.box), talk.draft);
    }
    showPlan(plan);
    return talk.root;
}

function startPlan() {
    talk = null;
    const say = messageBox('What should be built?', 'Say what a user can do afterwards, and what must not change.', 'Send to the project head', async (text, box) => {
        const about = Object.fromEntries(new FormData(box));
        const plan = await post('/plans', { text, project_id: about.project_id.trim(), repo_url: about.repo_url.trim() });
        history.replaceState(null, '', `#plan/${plan.id}`);
        await draw();
        $('say')?.focus();
    });
    say.box.prepend(projectField(), repoField(true), issuePicker(say));
    return h('div', { class: 'first' }, h('h2', {}, 'Plan a feature'),
        h('p', {}, 'Talk it over with the project head first. It asks when something is unclear and then shows you a draft. The team starts only after you approve it.'), say.box);
}

// Instead of typing, somebody can take an issue. The server reads it and puts its text into the message.
function issuePicker({ box, text }) {
    const list = h('div', { role: 'status' });
    const picker = h('details', { class: 'issues', ontoggle: async () => {
        if (!picker.open) return;
        const repo = box.querySelector('[name=repo_url]');
        if (!repo.reportValidity()) { picker.open = false; return; }
        list.replaceChildren(h('p', {}, 'Asking GitHub.'));
        try {
            const { issues } = await api(`/issues?repo_url=${encodeURIComponent(repo.value.trim())}`);
            list.replaceChildren(issues.length ? h('ul', { class: 'panel' }, issues.map(i => h('li', {}, h('button', { type: 'button', class: 'quiet', onclick: () => {
                text.value = `${i.title}\n${i.url}`;
                picker.open = false;
                text.focus();
            } }, h('b', {}, `#${i.number} ${i.title}`), h('small', {}, [`by ${i.by}`, ...i.labels].join(', ')))))) : h('p', {}, 'This repository has no open issues.'));
        } catch (e) { list.replaceChildren(h('p', { class: 'error' }, e.message)); }
    } }, h('summary', {}, 'Start from an open issue'), list);
    return picker;
}

async function refreshPlan() {
    const mine = talk;
    if (!mine) return;
    const plan = await api(`/plans/${mine.id}`).catch(() => null);
    if (talk !== mine) return;
    if (plan) showPlan(plan); else await draw();
}

function showPlan(plan) {
    const old = talk?.plan;
    if (talk?.id !== plan.id || (old && new Date(plan.updated_at) < new Date(old.updated_at))) return;
    talk.plan = plan;
    // Only new messages are added, so a screen reader does not read everything again.
    const shown = new Set([...talk.log.children].map(li => li.dataset.id)), who = { you: 'You', head: 'Project head', note: 'What changed' };
    talk.log.append(...plan.messages.filter(m => !shown.has(String(m.id))).map(m => h('li', { class: m.author, 'data-id': m.id }, h('b', {}, who[m.author]), h('p', {}, m.text))));
    const waits = !plan.approved_at && !plan.thinking && !plan.error && plan.messages.at(-1)?.asks;
    const state = plan.approved_at ? 'approved' : plan.thinking ? 'thinking' : plan.error || '';
    if (talk.notice.dataset.state !== state) {
        talk.notice.dataset.state = state;
        const step = (path, text) => h('button', { onclick: run(async () => showPlan(await post(`/plans/${plan.id}/${path}`))) }, text);
        talk.notice.replaceChildren(...[
            state === 'approved' && h('div', {}, h('p', {}, 'Approved. ', h('a', { href: '#board' }, 'The tasks are on the board.')),
                h('p', {}, 'When every task is finished you can save the whole job as a recording for the public replay page. Read the file before you publish it.'),
                h('div', { class: 'tools' }, h('button', { onclick: run(() => saveRecording(plan.id), 'Recording saved.') }, 'Save recording'))),
            state === 'thinking' && h('div', { class: 'thinking' }, h('p', {}, 'The project head is thinking. This can take a minute, and you can leave this page.'), step('stop', 'Stop')),
            plan.error && h('div', { class: 'stuck' }, h('p', {}, plan.error), step('again', 'Ask again')),
        ].filter(Boolean));
    }
    talk.box.hidden = Boolean(plan.approved_at);
    talk.send.disabled = plan.thinking;
    talk.label.textContent = waits ? 'Your answer' : plan.tasks.length ? 'Ask for a change' : 'Your message';
    const look = JSON.stringify([plan.version, plan.thinking, plan.approved_at, board.swarm_enabled]);
    if (talk.draft.dataset.look !== look) {
        const focus = talk.draft.contains(document.activeElement) && document.activeElement.dataset.focus;
        talk.draft.dataset.look = look;
        talk.draft.replaceChildren(...draftView(plan).flat().filter(Boolean));
        if (focus) focusDraft(focus);
    }
}

async function saveRecording(id) {
    const text = JSON.stringify(await api(`/plans/${id}/recording`), null, 1);
    const url = URL.createObjectURL(new Blob([text], { type: 'application/json' }));
    h('a', { href: url, download: 'recording.json' }).click();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
}

// After a change the buttons are new. Go back to the same one, or to its neighbour when it is gone or switched off.
function focusDraft(name) {
    const key = name.split(' ')[1];
    for (const wanted of [name, `up ${key}`, `down ${key}`, `edit ${key}`, 'add']) {
        const button = talk.draft.querySelector(`[data-focus="${CSS.escape(wanted)}"]`);
        if (button && !button.disabled) return button.focus({ preventScroll: true });
    }
}

const saveDraft = async tasks => showPlan(await api(`/plans/${talk.id}/tasks`, { method: 'PUT', body: { version: talk.plan.version, tasks } }));

function draftView(plan) {
    const tasks = plan.tasks, locked = plan.thinking || Boolean(plan.approved_at), number = new Map(tasks.map((t, i) => [t.key, i + 1]));
    const keep = action => async e => { const name = e.currentTarget.dataset.focus; await run(async () => { await action(); focusDraft(name); })(e); };
    const swap = i => { const next = [...tasks]; [next[i], next[i + 1]] = [next[i + 1], next[i]]; return saveDraft(next); };
    const move = (t, name, text, i) => {
        const [first, second] = [tasks[i], tasks[i + 1]], fixed = second?.depends_on.includes(first?.key);
        return h('button', { 'data-focus': `${name} ${t.key}`, 'aria-label': `${text}: ${t.title}`, disabled: locked || !first || !second || fixed,
            title: fixed ? 'One of the two builds on the other' : null, onclick: keep(() => swap(i)) }, text);
    };
    if (!tasks.length) {
        return [h('h2', {}, 'Draft'), h('p', {}, plan.approved_at ? 'This plan is approved.' : 'The tasks appear here as soon as the project head has enough to go on. You can change everything before you approve it.'),
            !locked && h('div', { class: 'tools' }, h('button', { 'data-focus': 'add', onclick: () => draftForm(null) }, 'Add a task yourself'), throwAway(plan))];
    }
    return [
        h('h2', {}, plan.approved_at ? 'What you approved' : `Draft with ${plural(tasks.length, 'task')}`),
        h('ol', { class: 'panel' }, tasks.map((t, i) => h('li', { 'data-dev': developer(t.category) },
            h('h3', {}, `${i + 1}. ${t.title}`),
            h('p', { class: 'facts' }, h('span', {}, h('i', { class: 'dot' }), roleTitle(developer(t.category))), h('span', {}, DIFFICULTY[t.complexity_score - 1][1]),
                t.depends_on.length > 0 && h('span', {}, `Builds on ${t.depends_on.map(k => number.get(k)).sort((a, b) => a - b).join(', ')}`)),
            t.brief && h('p', { class: 'long' }, t.brief),
            t.files?.length > 0 && h('p', { class: 'touches' }, `Files: ${t.files.join(', ')}`),
            t.acceptance_criteria && h('details', { open: true }, h('summary', {}, 'Done when'), h('p', { class: 'long' }, t.acceptance_criteria)),
            !plan.approved_at && h('div', { class: 'tools' },
                h('button', { 'data-focus': `edit ${t.key}`, 'aria-label': `Edit: ${t.title}`, disabled: locked, onclick: () => draftForm(t) }, 'Edit'),
                move(t, 'up', 'Up', i - 1), move(t, 'down', 'Down', i),
                h('button', { 'data-focus': `remove ${t.key}`, class: 'quiet', 'aria-label': `Remove: ${t.title}`, disabled: locked, onclick: keep(() => saveDraft(tasks.filter(x => x !== t))) }, 'Remove'))))),
        !plan.approved_at && h('div', { class: 'tools' }, h('button', { 'data-focus': 'add', disabled: locked, onclick: () => draftForm(null) }, 'Add a task yourself')),
        !plan.approved_at && h('div', { class: 'approve' },
            startField(),
            h('p', {}, board.swarm_enabled ? 'The team is on, so it starts at the time you choose here.' : 'After you approve, the tasks wait on the board until you switch the team on.',
                sideBySide(tasks) && ' Tasks that touch different files are worked on at the same time.'),
            h('div', { class: 'tools' }, h('button', { class: 'primary', disabled: locked, onclick: run(async () => {
                const { tasks: ids } = await post(`/plans/${plan.id}/approve`, { version: plan.version, start_at: talk.start?.value || null });
                toast(`${plural(ids.length, 'task')} created.`);
                location.hash = '#board';
            }) }, `Approve ${plural(tasks.length, 'task')}`), throwAway(plan))),
    ];
}

// When to begin. At night nobody else uses the free limits of the models. The choice stays when the draft is drawn again.
function startField() {
    if (!talk.start) {
        const at = (days, hour) => { const d = new Date(); d.setDate(d.getDate() + days); d.setHours(hour, 0, 0, 0); return d; };
        const times = [at(0, 22), at(1, 2), at(1, 6)].filter(d => d > new Date());
        talk.start = h('select', { 'data-focus': 'start' }, h('option', { value: '' }, 'Right away'), times.map(d => h('option', { value: d.toISOString() }, clock(d))));
    }
    return h('label', { class: 'when' }, 'Start ', talk.start);
}

const throwAway = plan => h('button', { class: 'quiet', disabled: plan.thinking, onclick: run(async () => {
    if (!confirm('Throw away this conversation and its draft?')) return;
    await api(`/plans/${plan.id}`, { method: 'DELETE' });
    location.hash = '#board';
}) }, 'Throw away');

// Does this task wait for the other one, directly or through others?
function waitsFor(tasks, key, other, seen = new Set()) {
    if (seen.has(key)) return false;
    seen.add(key);
    const before = tasks.find(t => t.key === key)?.depends_on || [];
    return before.includes(other) || before.some(k => waitsFor(tasks, k, other, seen));
}

// Are there two tasks that the team can work on at the same time?
const sideBySide = tasks => tasks.some((a, i) => a.files?.length && tasks.slice(i + 1).some(b => b.files?.length && !b.files.some(f => a.files.includes(f))
    && !waitsFor(tasks, a.key, b.key) && !waitsFor(tasks, b.key, a.key)));

function draftForm(task) {
    const tasks = talk.plan.tasks, version = talk.plan.version;
    const parents = tasks.filter(t => !task || (t.key !== task.key && !waitsFor(tasks, t.key, task.key)));
    form(task ? 'Edit task' : 'Add a task', [
        field('title', 'Title', { required: true, maxlength: 200, value: task?.title }),
        categoryField(task?.category || 'general'), difficultyField(task?.complexity_score || 2),
        field('brief', 'What to do', { tag: 'textarea', rows: 5, maxlength: 4000, value: task?.brief }),
        field('acceptance_criteria', 'Done when', { tag: 'textarea', rows: 3, maxlength: 2000, value: task?.acceptance_criteria }),
        parents.length > 0 && h('fieldset', {}, h('legend', {}, 'Builds on'), parents.map(t => h('label', { class: 'check' },
            h('input', { type: 'checkbox', name: `after ${t.key}`, checked: task?.depends_on.includes(t.key) }), t.title)))],
    task ? 'Save' : 'Add', async data => {
        const changed = { key: task?.key || '', title: data.title, category: data.category, brief: data.brief, acceptance_criteria: data.acceptance_criteria,
            complexity_score: Number(data.complexity_score), depends_on: parents.map(t => t.key).filter(k => `after ${k}` in data) };
        if (talk?.plan.version !== version) throw new Error('The draft changed in the meantime. Close this and look at it again.');
        await saveDraft(task ? tasks.map(t => t.key === task.key ? changed : t) : [...tasks, changed]);
        $('form').addEventListener('close', () => focusDraft(task ? `edit ${task.key}` : 'add'), { once: true });
    });
}

// ---- Team and models ----

// Requests and tokens of a day are two limits. The bar shows the one that is nearer.
function usedToday(m) {
    const text = `${m.used_today} of about ${m.daily}` + (m.daily_tokens ? ` requests, ${Math.round(m.tokens_today / 1000)}k of ${m.daily_tokens / 1000}k tokens` : '');
    const share = Math.max(m.used_today / m.daily, m.daily_tokens ? m.tokens_today / m.daily_tokens : 0);
    return [h('meter', { max: 1, value: Math.min(share, 1), 'aria-label': text }), ` ${text}`];
}

async function drawTeam() {
    const [{ roles: team }, { providers, usage }] = await Promise.all([api('/team'), api('/models')]);
    const usable = providers.filter(p => p.models.length);
    return [
        h('div', { class: 'heading' }, h('h2', {}, 'Who does what'),
            h('p', {}, 'Each role prefers other models, so the free quotas are used side by side. The order changes with results, limits and how much of today\'s quota is left.')),
        h('ul', { class: 'panel team' }, team.map(r => h('li', { 'data-dev': r.key },
            h('div', {}, h('h3', {}, h('i', { class: 'dot' }), r.title), h('p', {}, r.job, '.', r.small_models && ' Uses small models.')),
            r.next.length ? h('ol', { class: 'chain', 'aria-label': 'Models in the order they are asked' }, r.next.map(id => h('li', {}, shortModel(id), ' ', h('small', {}, providers.find(p => p.name === id.split('/')[0])?.label || ''))))
                : h('p', { class: 'error' }, 'No model is free right now.')))),
        h('div', { class: 'heading' }, h('h2', {}, 'Models'),
            h('button', { onclick: run(async () => { await post('/models/refresh'); await draw(); }, 'Looked up the models again.') }, 'Look for new models')),
        usable.length ? null : h('p', { class: 'empty' }, 'No models yet. ', h('a', { href: '#keys' }, 'Add a key'), ' for at least one provider.'),
        usable.map(p => h('section', { class: 'provider' }, h('h3', {}, p.label, p.problem && h('span', { class: 'error' }, ` ${p.problem}`)),
            h('div', { class: 'scroll', tabindex: 0 }, h('table', {},
                h('thead', {}, h('tr', {}, ['Model', 'Used today', 'Code accepted', 'State'].map(x => h('th', { scope: 'col' }, x)))),
                h('tbody', {}, p.models.slice(0, 12).map(m => h('tr', {}, h('td', {}, m.name),
                    h('td', {}, m.daily ? usedToday(m) : 'No limit'),
                    h('td', {}, m.tried ? `${m.passed} of ${m.tried}` : 'Not tried yet'),
                    h('td', {}, m.rests_for ? `Rests ${m.rests_for > 90 ? plural(Math.ceil(m.rests_for / 60), 'minute') : m.rests_for + ' s'}: ${m.reason}` : 'Free')))))))),
        usage.length > 0 && [h('div', { class: 'heading' }, h('h2', {}, 'Used in the last 7 days')),
            h('div', { class: 'scroll', tabindex: 0 }, h('table', {},
                h('thead', {}, h('tr', {}, ['Role', 'Model', 'Calls', 'Errors', 'Tokens', 'Average time'].map(x => h('th', { scope: 'col' }, x)))),
                h('tbody', {}, usage.map(u => h('tr', {}, h('td', {}, roleTitle(u.role)), h('td', {}, `${u.provider}: ${u.model}`), h('td', {}, u.calls), h('td', {}, u.errors),
                    h('td', {}, Number(u.tokens || 0).toLocaleString()), h('td', {}, u.ms ? `${(u.ms / 1000).toFixed(1)} s` : ''))))))],
    ];
}

// ---- Scoreboard ----

const LEVELS = [['easy', 'Easy'], ['medium', 'Medium'], ['hard', 'Hard']];
const named = row => row.kind === 'model' ? shortModel(row.model) : row.label;
const JOB = {
    team: row => `All of them together: write, test, review and repair.${row.model ? ` Models from ${row.model}.` : ''}`,
    tool: row => `Coding tool. It may look around and run code.${row.model ? ` Uses ${shortModel(row.model)}.` : ''}`,
    model: row => `Model alone, with one answer. Reached through ${row.model.split('/')[0]}.`,
};
const duration = s => s < 90 ? `${Math.max(1, Math.round(s))} s` : `${(s / 60).toFixed(1)} min`;

async function drawScores() {
    const [{ tasks, rows, picker }, own] = await Promise.all([api('/scoreboard'), api('/results')]);
    if (!rows.length) return h('div', { class: 'empty' }, h('h2', {}, 'Nothing measured yet'), h('p', {}, 'docs/SCOREBOARD.md explains how to measure a coding tool or a model.'));
    const of = (row, level) => tasks.filter(t => t.level === level && row.results[t.name]);
    const cell = (row, t) => {
        const r = row.results[t.name];
        return h('td', { class: r ? r.solved ? 'yes' : 'no' : '' }, r ? [r.solved ? 'Solved' : 'Not solved', ' ', h('small', {}, duration(r.seconds))] : 'Not measured');
    };
    return [
        h('div', { class: 'heading' }, h('h2', {}, 'Who solves the most'),
            h('p', {}, `Everybody gets the same ${tasks.length} coding tasks and one try. Hidden tests decide, not another model. A lead of one or two tasks can be luck.`)),
        h('ol', { class: 'panel scores' }, rows.map(row => {
            const measured = Object.keys(row.results).length;
            return h('li', {},
                h('div', {}, h('h3', {}, named(row)),
                    h('p', { class: 'about' }, JOB[row.kind](row),
                        ` Usually ${duration(row.seconds)} per task.`, measured < tasks.length && ` ${plural(tasks.length - measured, 'task')} not measured yet.`)),
                h('dl', {}, LEVELS.filter(([level]) => of(row, level).length).map(([level, name]) => {
                    const mine = of(row, level), solved = mine.filter(t => row.results[t.name].solved).length;
                    return h('div', {}, h('dt', {}, `${name} `, h('b', {}, `${solved} of ${mine.length}`)),
                        h('dd', { class: 'marks', 'aria-hidden': 'true' }, mine.map((_, i) => h('i', { class: i < solved ? 'yes' : '' }))));
                })),
                h('p', { class: 'total' }, h('b', {}, `${row.solved} of ${measured}`), h('span', {}, 'solved')));
        })),
        h('div', { class: 'heading' }, h('h2', {}, 'Every task')),
        h('div', { class: 'scroll', tabindex: 0, role: 'region', 'aria-label': 'Result of every task' }, h('table', { class: 'results' },
            h('thead', {}, h('tr', {}, h('th', { scope: 'col' }, 'Task'), rows.map(r => h('th', { scope: 'col' }, named(r))))),
            h('tbody', {}, tasks.map(t => h('tr', {}, h('th', { scope: 'row' }, t.title, ' ', h('small', {}, `${LEVELS.find(l => l[0] === t.level)?.[1]}, ${t.language === 'python' ? 'Python' : 'JavaScript'}`)), rows.map(r => cell(r, t))))))),
        h('div', { class: 'heading' }, h('h2', {}, 'What went wrong')),
        rows.map(row => {
            const missed = tasks.filter(t => row.results[t.name] && !row.results[t.name].solved);
            return h('details', { class: 'missed' }, h('summary', {}, `${named(row)}: ${missed.length ? plural(missed.length, 'task') : 'nothing'}`),
                h('ul', {}, missed.map(t => h('li', {}, h('b', {}, t.title), ' ', row.results[t.name].why,
                    row.results[t.name].merged && ' Its own tests and its review did not notice, so it was merged.'))));
        }),
        h('p', { class: 'measured' }, `Measured ${[...new Set(rows.map(r => r.measured))].sort().join(', ')}. Tools and models change, so newer versions can do better or worse.`),
        picker && drawPicker(picker),
        ownResults(own),
    ];
}

// How the real work ended. Small numbers say little, so the numbers stand there and not a percentage.
function ownResults({ accepted, all, kinds, sizes }) {
    const table = (title, rows) => rows.length > 0 && h('div', { class: 'scroll', tabindex: 0, role: 'region', 'aria-label': title }, h('table', { class: 'results' },
        h('thead', {}, h('tr', {}, h('th', { scope: 'col' }, title), h('th', { scope: 'col' }, 'Merged'))),
        h('tbody', {}, rows.map(r => h('tr', {}, h('th', { scope: 'row' }, r.name), h('td', {}, `${r.accepted} of ${r.all}`))))));
    return [
        h('div', { class: 'heading' }, h('h2', {}, 'Your own projects'),
            h('p', {}, all ? `${accepted} of ${plural(all, 'finished task')} were merged. What fails often is better done by you, or in smaller steps.` : 'As soon as the team has finished a task, you see here which kinds and sizes work out.')),
        table('Kind of work', kinds), table('Size of the change', sizes),
    ];
}

function drawPicker({ order, lead, answers, tasks, trained_on: learned, scoreboard }) {
    const rows = [['Guessing', order.guessing], ['The trained model, from the text of the task', order.picker], ['Knowing how the other models did on the task', order.ceiling]];
    return [
        h('div', { class: 'heading' }, h('h2', {}, 'Can a trained model choose better?'),
            h('p', {}, `Not yet, so it is not used. A small prediction model learned from ${learned.toLocaleString()} answers which tasks a model will solve. Then it had one exam: ${answers} answers to ${tasks} tasks it had never seen.`)),
        h('div', { class: 'scroll', tabindex: 0, role: 'region', 'aria-label': 'Result of the trained model' }, h('table', { class: 'results' },
            h('thead', {}, h('tr', {}, h('th', { scope: 'col' }, 'Who puts the tasks in order, from likely solved to unlikely'), h('th', { scope: 'col' }, 'Score'))),
            h('tbody', {}, rows.map(([name, score]) => h('tr', {}, h('th', { scope: 'row' }, name), h('td', {}, score.toFixed(2))))))),
        h('p', { class: 'measured' }, `0.5 is guessing and 1 is perfect. Its lead over simply using the pass rate of each model was ${lead.middle.toFixed(3)}, but luck alone can move that between ${lead.low.toFixed(3)} and ${lead.high.toFixed(3)}. On the tasks of this scoreboard it reached ${scoreboard.order.toFixed(2)}. docs/PICKER.md explains the method.`),
    ];
}

// ---- Keys ----

async function drawKeys() {
    const [{ providers }, keys, { runners, easy }] = await Promise.all([api('/models'), api('/credentials'), api('/runners')]);
    const names = new Set(providers.map(p => p.name)), isGitHub = k => /github/i.test(k.tool_name);
    const github = keys.filter(isGitHub), other = keys.filter(k => !names.has(k.tool_name) && !isGitHub(k));
    const named = k => h('p', { class: 'key' }, h('span', {}, k.account_label, k.ends && [', ends in ', h('span', { class: 'whole' }, k.ends)]), remove(k));
    const test = (name, label) => h('button', { 'aria-label': `Test the key for ${label}`, onclick: run(async () => {
        const { kind, message } = await post('/credentials/test', { tool_name: name });
        toast(message, kind !== 'good');
        await draw();
    }) }, 'Test key');
    const remove = k => h('button', { onclick: run(async () => {
        if (!confirm(`Delete the key "${k.account_label}"?`)) return;
        await api(`/credentials/${k.id}`, { method: 'DELETE' });
        await draw();
    }) }, 'Delete');
    return [
        h('div', { class: 'heading' }, h('h2', {}, 'Access to GitHub'),
            h('p', {}, 'The team needs a token to push branches and open pull requests. Create a fine-grained token for one repository, with read and write access to contents and pull requests. Let it also read actions and issues: then the team waits for the checks of the repository, and a plan can start from an issue.')),
        h('ul', { class: 'panel' }, h('li', {}, h('h3', {}, 'GitHub token'),
            h('div', {}, github.length ? github.map(named) : h('p', {}, 'No token yet')),
            h('div', { class: 'tools' }, h('button', { onclick: () => keyForm({ name: 'GitHub PAT', label: 'GitHub' }, github) }, github.length ? 'Replace token' : 'Add token'),
                github.length > 0 && test('GitHub PAT', 'GitHub'),
                link('https://github.com/settings/personal-access-tokens/new', 'Create a token')))),
        h('div', { class: 'heading' }, h('h2', {}, 'Keys for the models'),
            h('p', {}, 'Every provider here has free models. The more keys the team has, the longer the free quota lasts. Each key is tested before it is saved, stored encrypted and never shown again.')),
        h('p', { class: 'warning' }, 'Some free plans may use what you send to train their models. Read the terms of a provider before you use it on private code.'),
        h('ul', { class: 'panel' }, providers.filter(p => p.name !== 'ollama' || p.models.length).map(p => {
            const mine = keys.filter(k => k.tool_name === p.name), problem = p.has_key && p.problem;       // no key is no mistake
            return h('li', {}, h('div', {}, h('h3', {}, p.label),
                h('p', { class: problem ? 'error' : '' }, problem || (p.models.length ? `${plural(p.models.length, 'model')} ready` : p.has_key ? 'No models found' : 'No key yet'))),
                h('div', {}, mine.map(named),
                p.has_key && !mine.length && p.name !== 'ollama' && h('p', {}, 'The key comes from the server settings.')),
                p.name !== 'ollama' && h('div', { class: 'tools' }, h('button', { onclick: () => keyForm(p, mine) }, p.has_key ? 'Replace key' : 'Add key'), p.has_key && test(p.name, p.label), link(p.signup, 'Get a free key')));
        })),
        h('div', { class: 'heading' }, h('h2', {}, 'Coding tools on your computer'), h('button', { onclick: runnerForm }, 'Connect a computer'),
            h('p', {}, 'Tools such as OpenCode can write code for the team while your computer is on. Every change still goes through the same tests and the same review. When no computer is there, the free models do the work.')),
        runners.length > 0 && h('ul', { class: 'panel' }, runners.map(r => h('li', {}, h('div', {}, h('h3', {}, r.name),
            h('p', {}, r.task_id ? `${r.tool} works on task #${r.task_id}` : r.online ? 'Connected, waits for work' : 'Not connected right now')),
            h('div', {}, r.tools.map(t => h('p', { class: t.rests_for ? 'error' : '' }, `${t.name}, uses ${shortModel(t.model)}`, t.rests_for > 0 && `. ${t.reason}, so it rests for ${plural(Math.ceil(t.rests_for / 60), 'minute')}`))),
            h('div', { class: 'tools' }, h('button', { 'aria-label': `Disconnect ${r.name}`, onclick: run(async () => {
                if (!confirm(`Disconnect "${r.name}"? Its key stops working.`)) return;
                await api(`/runners/${r.id}`, { method: 'DELETE' });
                await draw();
            }) }, 'Disconnect'))))),
        runners.length > 0 && h('div', { class: 'tools' }, h('label', { class: 'check' }, h('input', { type: 'checkbox', checked: easy, onchange: async e => {
            try { await post('/runners/easy', { enabled: e.target.checked }); } catch (error) { toast(error.message, true); }
        } }), 'Give them easy tasks as well, not only medium and hard ones')),
        h('div', { class: 'heading' }, h('h2', {}, 'Accounts of your coding tools'), h('button', { onclick: () => keyForm(null, []) }, 'Add account')),
        other.length ? h('div', { class: 'scroll', tabindex: 0 }, h('table', {},
            h('thead', {}, h('tr', {}, ['Tool', 'Account', 'State', ''].map(x => h('th', { scope: 'col' }, x)))),
            h('tbody', {}, other.map(k => h('tr', {}, h('td', {}, k.tool_name), h('td', {}, k.account_label), h('td', {}, k.status), h('td', {}, remove(k)))))))
            : h('p', {}, 'None. You need these only if tools such as Cursor share accounts through the orchestrator.'),
        drawSafety(),
    ];
}

const SAFETY = { good: ['good', 'In order'], look: ['ask', 'Worth a look'], bad: ['bad', 'Needs to be fixed'] };

// It can take a moment, because the packages are looked up on the internet. The rest of the page does not wait for it.
function drawSafety() {
    const list = h('ul', { class: 'panel safety' }, h('li', {}, 'Checking…'));
    api('/security').then(items => list.replaceChildren(...items.map(({ state, title, text }) => {
        const [sign, meaning] = SAFETY[state];
        return h('li', { class: state }, h('h3', {}, h('span', { role: 'img', 'aria-label': meaning }, icon(sign)), title), h('p', {}, text));
    })), error => list.replaceChildren(h('li', {}, h('p', { class: 'error' }, error.message))));
    return [
        h('div', { class: 'heading' }, h('h2', {}, 'Is everything safe?'),
            h('p', {}, 'What protects your keys and your repositories right now. What needs you comes first.')),
        list,
    ];
}

// ---- Connect ----

function drawConnect() {
    const server = { url: `${location.origin}/mcp`, headers: { Authorization: 'Bearer YOUR_MCP_AUTH_TOKEN' } };
    const tools = [
        ['Cursor', 'Add this to .cursor/mcp.json in your project, or to ~/.cursor/mcp.json for all projects.', { mcpServers: { orchestrator: server } }],
        ['Claude Code', 'Run this in a terminal.', `claude mcp add --transport http orchestrator ${server.url} --header "Authorization: Bearer YOUR_MCP_AUTH_TOKEN"`],
        ['Antigravity', 'Add this to mcp_config.json.', { mcpServers: { orchestrator: { serverUrl: server.url, headers: server.headers } } }],
        ['Kiro', 'Add this to .kiro/settings/mcp.json.', { mcpServers: { orchestrator: server } }],
    ];
    return [
        h('div', { class: 'heading' }, h('h2', {}, 'Connect a coding tool'),
            h('p', {}, 'Tools that speak MCP can take tasks from the same board, report results and read the shared project notes. Put your own token in place of YOUR_MCP_AUTH_TOKEN.')),
        tools.map(([name, how, config]) => {
            const text = typeof config === 'string' ? config : JSON.stringify(config, null, 2);
            return h('section', { class: 'connect' }, h('h3', {}, name), h('p', {}, how), h('pre', { tabindex: 0 }, text),
                h('button', { onclick: run(() => navigator.clipboard.writeText(text), 'Copied.') }, 'Copy'));
        }),
        h('p', {}, 'Then ask the tool: “Get my next task from the orchestrator and work on it.”'),
    ];
}

// ---- Forms ----

function field(name, label, props = {}, help) {
    const { tag = 'input', options, value, ...rest } = props;
    return h('div', { class: 'field' }, h('label', { for: `f-${name}` }, label),
        h(tag, { id: `f-${name}`, name, value: tag === 'input' ? value : null, ...rest },
            options ? options.map(([v, text]) => h('option', { value: v, selected: v === value }, text)) : tag === 'textarea' && value),
        help && h('small', {}, help));
}

// No password field on purpose. Browsers fill those in by themselves, behind dots, and a pasted key would be added to what is there.
function secretField(name, label) {
    const input = h('input', { id: `f-${name}`, name, class: 'secret', required: true, autocomplete: 'off', spellcheck: 'false', autocapitalize: 'off', autocorrect: 'off',
        onpaste: e => {     // what you paste is the whole key
            e.preventDefault();
            input.value = e.clipboardData.getData('text').trim();
        } });
    return h('div', { class: 'field' }, h('label', { for: `f-${name}` }, label), input,
        h('label', { class: 'check' }, h('input', { type: 'checkbox', onchange: e => input.classList.toggle('secret', !e.target.checked) }), 'Show it'));
}

function form(title, fields, button, submit) {
    const box = $('form'), error = h('p', { class: 'error', role: 'alert' }), send = h('button', { class: 'primary' }, button);
    box.replaceChildren(h('form', { onsubmit: async e => {
        e.preventDefault();
        send.disabled = true;
        error.textContent = '';
        try {
            await submit(Object.fromEntries([...new FormData(e.target)].map(([k, v]) => [k, v.trim()])));
            box.close();
        } catch (problem) {
            error.textContent = problem.message;
        } finally {
            send.disabled = false;
        }
    } }, h('h2', { id: 'form-title' }, title), fields, error,
    h('div', { class: 'tools' }, send, h('button', { type: 'button', onclick: () => box.close() }, 'Close'))));
    box.showModal();
}

const lastTask = () => visible().at(-1) || {};
const repoField = required => field('repo_url', 'GitHub repository', { type: 'url', required, value: lastTask().repo_url || '', placeholder: 'https://github.com/you/project' },
    required ? null : 'Without a repository the team leaves the task to your coding tools.');
const projectField = () => field('project_id', 'Project', { required: true, value: project || lastTask().project_id || '', placeholder: 'shop' });

const CATEGORIES = ['frontend', 'backend', 'database', 'cloud', 'docs', 'testing', 'general'];
const DIFFICULTY = [[1, 'Very easy, for a junior'], [2, 'Easy, for a junior'], [3, 'Medium, for a senior'], [4, 'Hard, for a senior'], [5, 'Very hard, for a senior']];
const categoryField = value => field('category', 'For', { tag: 'select', value, options: CATEGORIES.map(c => [c, roleTitle(developer(c))]) });
const difficultyField = value => field('complexity_score', 'Difficulty', { tag: 'select', value, options: DIFFICULTY });

function taskForm() {
    form('Add one task', [projectField(), repoField(false),
        field('title', 'Title', { required: true, maxlength: 200 }),
        categoryField(), difficultyField(),
        field('description', 'What to do', { tag: 'textarea', rows: 4 }),
        field('acceptance_criteria', 'Done when', { tag: 'textarea', rows: 2 }),
        field('days', 'How often', { tag: 'select', options: [['', 'Once'], ['1', 'Every night'], ['7', 'Every week']] }, 'A job that repeats starts at night and needs a repository. You always see its result before it is merged, and it waits while an earlier result is still open.'),
        field('depends_on', 'Builds on tasks', { placeholder: '3, 4', pattern: '[#0-9, ]*' }, 'Numbers of the tasks that have to be finished first.')],
    'Add task', async data => {
        const { days, depends_on, ...job } = data;
        if (days) {
            if (!data.repo_url) throw new Error('A job that repeats needs a GitHub repository.');
            const first = new Date();
            if (first.getHours() >= 2) first.setDate(first.getDate() + 1);
            first.setHours(2, 0, 0, 0);
            await post('/repeats', { ...job, days: Number(days), complexity_score: Number(data.complexity_score), first_at: first.toISOString() });
            return toast(`It starts ${clock(first)}.`);
        }
        delete data.days;
        await post('/tasks', { ...data, repo_url: data.repo_url || null, complexity_score: Number(data.complexity_score), depends_on: (data.depends_on.match(/\d+/g) || []).map(Number) });
        toast('Task added.');
    });
}

function keyForm(provider, old) {
    form(provider ? `Key for ${provider.label}` : 'Add account', [
        !provider && field('tool_name', 'Tool', { required: true, placeholder: 'cursor' }),
        field('account_label', 'Name for this key', { required: true, value: provider ? 'main' : '' }),
        secretField('api_key', 'Key')],
    'Save key', async data => {
        const { message } = await post('/credentials', { tool_name: provider?.name, ...data });
        for (const k of old.filter(k => k.account_label !== data.account_label)) await api(`/credentials/${k.id}`, { method: 'DELETE' });
        toast(message);
        await draw();
    });
}

function runnerForm() {
    let key = '';
    form('Connect a computer', [
        h('p', {}, 'The computer needs Python, Docker and a copy of the orchestrator project.'),
        field('name', 'Name of the computer', { required: true, maxlength: 60, placeholder: 'My laptop' })],
    'Create a key', async data => {
        key = (await post('/runners', data)).key;
        $('form').addEventListener('close', () => { showRunnerKey(key); draw(); }, { once: true });
    });
}

function showRunnerKey(key) {
    const box = $('form'), command = 'python runner/run.py setup';
    box.replaceChildren(h('div', {}, h('h2', { id: 'form-title' }, 'Your key'),
        h('p', { class: 'warning' }, 'It is shown only now. It can fetch and return jobs, and nothing else.'),
        h('pre', { tabindex: 0 }, key), h('div', { class: 'tools' }, h('button', { onclick: run(() => navigator.clipboard.writeText(key), 'Copied.') }, 'Copy key')),
        h('p', {}, 'On that computer, open a terminal in the orchestrator folder and run this. It asks for the address of this page and for the key.'),
        h('pre', { tabindex: 0 }, `${command}\npython runner/run.py build\npython runner/run.py`), h('p', {}, `Address: ${location.origin}`),
        h('div', { class: 'tools' }, h('button', { class: 'primary', onclick: () => box.close() }, 'I have copied it'))));
    box.showModal();
}

// ---- Pages ----

const PAGES = { board: drawBoard, plan: drawPlan, team: drawTeam, scores: drawScores, keys: drawKeys, connect: drawConnect };
const place = () => location.hash.slice(1).split('/');
let drawing = 0, shown = null;

// Changes the page softly. Behind an open task or form it happens at once, because moving parts would lie above it.
async function swap(change, moving = false) {
    if (!document.startViewTransition || document.hidden || document.querySelector('dialog[open]') || matchMedia('(prefers-reduced-motion: reduce)').matches) return change();
    document.documentElement.classList.toggle('moving', moving);
    const step = document.startViewTransition(change);
    step.ready.catch(() => {});
    step.finished.catch(() => {}).finally(() => { if (!document.activeViewTransition) document.documentElement.classList.remove('moving'); });
    await step.updateCallbackDone;
}

async function draw(moving = null) {
    const mine = ++drawing, name = PAGES[place()[0]] ? place()[0] : 'board', page = $('page');
    const address = name === 'plan' ? place().join('/') : name, fresh = shown !== address;
    for (const a of document.querySelectorAll('nav a')) {
        if (a.hash === '#' + (name === 'plan' ? 'board' : name)) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
    }
    $('swarm').setAttribute('aria-checked', String(board.swarm_enabled));
    $('swarm').textContent = board.swarm_enabled ? 'Team is on' : 'Team is off';
    const show = parts => {
        if (mine !== drawing) return;
        const before = document.activeElement, index = !fresh && page.contains(before) ? [...page.querySelectorAll('button, select, input')].indexOf(before) : -1;
        const left = page.querySelector('.map')?.scrollLeft;
        page.replaceChildren(...[parts].flat(3).filter(Boolean));
        page.removeAttribute('aria-busy');
        shown = address;
        if (fresh) window.scrollTo(0, 0);
        if (index >= 0) page.querySelectorAll('button, select, input')[index]?.focus({ preventScroll: true });
        if (left && page.querySelector('.map')) page.querySelector('.map').scrollLeft = left;
    };
    // A page that needs longer shows its shape, so a click always has an answer.
    const wait = fresh && setTimeout(() => {
        if (mine !== drawing) return;
        page.setAttribute('aria-busy', 'true');
        page.replaceChildren(bones(7));
        window.scrollTo(0, 0);
    }, 160);
    try {
        const content = await PAGES[name]();
        clearTimeout(wait);
        if (mine !== drawing) return;
        if (fresh || moving) await swap(() => show(content), Boolean(moving)); else show(content);
    } catch (e) {
        clearTimeout(wait);
        if (mine !== drawing) return;
        if (!fresh || $('app').hidden) return toast(e.message, true);
        show(h('div', { class: 'empty' }, h('h2', {}, 'This page could not be loaded'), h('p', {}, e.message), h('button', { onclick: () => { shown = null; draw(); } }, 'Try again')));
    }
}

// Waits for the server to say that something changed. No timer asks every few seconds.
async function listen() {
    const mine = ++listening;
    while (mine === listening) {
        try {
            await api(`/changes?since=${board.version}`);
            const next = await api('/board');
            if (mine !== listening) return;
            const changed = next.version !== board.version || !$('offline').hidden;
            const before = new Map(board.tasks.map(t => [t.id, t.status])), moved = next.tasks.some(t => before.get(t.id) !== t.status);
            board = next;
            $('offline').hidden = true;
            if (changed) {
                if (['', 'board', 'task'].includes(place()[0])) await draw(moved);
                if (place()[0] === 'plan') await refreshPlan();
                if (place()[0] === 'keys' && !$('form').open) await draw();
                if ($('drawer').open) await drawTask();
            }
        } catch (e) {
            if (mine !== listening) return;
            $('offline').hidden = false;
            await new Promise(r => setTimeout(r, 3000));
        }
    }
}

async function start() {
    const [first, team] = await Promise.all([api('/board'), api('/team')]);
    board = first;
    roles = team.roles;
    $('login').hidden = $('boot').hidden = true;
    $('app').hidden = false;
    shown = null;
    await draw();
    listen();
    await followAddress();
}

function signOut() {
    listening++;
    token = null;
    localStorage.removeItem('mcp_auth_token');
    $('drawer').close();
    $('form').close();
    $('app').hidden = true;
    $('login').hidden = false;
    $('token').focus();
}

$('login-form').addEventListener('submit', async e => {
    e.preventDefault();
    token = $('token').value.trim();
    $('login-error').textContent = '';
    try {
        await start();
        localStorage.setItem('mcp_auth_token', token);
        $('token').value = '';
    } catch (error) {
        $('login-error').textContent = error.message === 'The token is not valid any more.' ? 'This token is not correct.' : error.message;
    }
});
$('sign-out').addEventListener('click', signOut);
$('swarm').addEventListener('click', run(async () => {
    const on = !board.swarm_enabled;
    await post('/swarm/toggle', { enabled: on });
    board = await api('/board');
    toast(on ? 'The team starts working.' : 'The team takes no new tasks. What it is working on now is still finished.');
    await draw();
}));
$('drawer').addEventListener('close', () => {
    if (String(openTask) === $('drawer').dataset.id && !$('drawer').open) closeTask();
    // The board may have been drawn again in the meantime. Then the card has to be found again.
    if (document.activeElement === document.body || $('drawer').contains(document.activeElement)) document.querySelector(`#page [data-task="${CSS.escape($('drawer').dataset.id || '')}"]`)?.focus({ preventScroll: true });
});
$('drawer').addEventListener('click', e => { if (e.target === $('drawer')) $('drawer').close(); });
window.addEventListener('hashchange', () => {
    if ($('app').hidden) return;   // nobody is signed in yet
    draw();
    $('page').focus({ preventScroll: true });
    followAddress();
});

if (token) {
    $('boot').hidden = false;
    setTimeout(() => { $('boot').textContent = 'Still loading. The database may be waking up.'; }, 4000);
    start().catch(e => { $('boot').hidden = true; if (token) { $('login').hidden = false; $('login-error').textContent = e.message; } });
} else $('login').hidden = false;
