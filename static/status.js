'use strict';

// The status page. It only reads: everything it shows comes from /dashboard/data, which has the same password.

// Titles and error messages come from language models and other people, so text is always added as text, never as HTML.
function h(tag, props = {}, ...children) {
    const el = document.createElement(tag);
    for (const [key, value] of Object.entries(props)) if (value != null && value !== false) el.setAttribute(key, value === true ? '' : value);
    el.append(...children.flat(3).filter(c => c != null && c !== false));
    return el;
}

const ICONS = {
    wait: 'M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM10 6.200V10l2.600 1.600',
    work: 'M10 3a7 7 0 1 1-7 7',
    ask: 'M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM10 6.500v4.200M10 13.400v.1',
    bad: 'M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM7.700 7.700l4.600 4.600M12.300 7.700l-4.600 4.600',
    good: 'M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM7 10.200l2.100 2.100L13.200 8',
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

const STATUS = {
    ready: ['Ready to start', 'wait'], blocked: ['Waits for other tasks', 'wait'], waiting_quota: ['Waits for free quota', 'wait'],
    in_progress: ['In progress', 'work'], pending: ['Needs your decision', 'ask'], failed: ['Failed', 'bad'],
    tests_failed: ['Not good enough yet', 'bad'], stalled: ['No sign of life', 'bad'], done: ['Done', 'good'], cancelled: ['Cancelled', 'bad'],
};
const WAITING = ['ready', 'blocked', 'waiting_quota'], NEEDS_YOU = ['pending', 'failed', 'tests_failed', 'stalled'], FINISHED = ['done', 'cancelled'];

const plural = (n, word) => `${n.toLocaleString()} ${word}${n === 1 ? '' : 's'}`;
const seconds = ms => ms == null ? '' : `${(ms / 1000).toFixed(ms < 10000 ? 1 : 0)} s`;
function when(time) {
    const date = new Date(time), s = (Date.now() - date) / 1000, far = Math.abs(s);
    const text = far < 60 ? (s < 0 ? 'in a moment' : 'just now') : far < 3600 ? `${Math.floor(far / 60)} min` : far < 86400 ? `${Math.floor(far / 3600)} h` : date.toLocaleDateString();
    return h('time', { datetime: time, title: date.toLocaleString() }, far < 60 || far >= 86400 ? text : s < 0 ? `in ${text}` : `${text} ago`);
}
const state = (kind, sign, text) => h('span', { class: kind }, h('span', { class: 'now' }, icon(sign), text));

// columns: [title, class, cell of a row]. The first column names the row.
function table(rows, columns) {
    return h('div', { class: 'scroll' }, h('table', {},
        h('thead', {}, h('tr', {}, columns.map(([title, kind]) => h('th', { scope: 'col', class: kind }, title)))),
        h('tbody', {}, rows.map(row => h('tr', {}, columns.map(([, kind, cell], i) => h(i ? 'td' : 'th', { class: kind, scope: i ? null : 'row' }, cell(row))))))));
}

const TASKS = [
    ['Task', null, t => `#${t.id} ${t.title}`],
    ['Status', null, t => [state(t.status, ...(STATUS[t.status] || [t.status, 'ask']).toReversed()), t.retry_count > 0 && h('small', {}, `Tried again ${plural(t.retry_count, 'time')}`)]],
    ['Kind', 'extra', t => t.category],
    ['Taken by', 'extra', t => t.worker || ''],
    ['Pull request', 'extra', t => /^https?:\/\//.test(t.pr_url || '') ? h('a', { href: t.pr_url, target: '_blank', rel: 'noopener noreferrer' }, `Number ${t.pr_url.split('/').pop()}`) : ''],
    ['Changed', 'extra', t => when(t.updated_at)],
];
const MODELS = [
    ['Model', null, m => [m.model, h('small', { style: 'display:block' }, m.provider)]],
    ['Calls', 'number', m => m.calls.toLocaleString()],
    ['Failed', 'number', m => m.failed.toLocaleString()],
    ['Tokens', 'number extra', m => m.tokens.toLocaleString()],
    ['Usual time', 'number extra', m => seconds(m.ms)],
    ['Last call', 'extra', m => when(m.last_at)],
];
const CALLS = [
    ['Model', null, c => [c.model, h('small', { style: 'display:block' }, c.provider)]],
    ['Result', null, c => [c.ok ? state('done', 'good', 'Worked') : state('failed', 'bad', 'Failed'), !c.ok && c.error && h('small', {}, c.error)]],
    ['Role', 'extra', c => c.role],
    ['Task', 'extra', c => c.task_id ? h('a', { href: `/#task/${c.task_id}` }, `#${c.task_id}`) : ''],
    ['Time', 'number extra', c => seconds(c.duration_ms)],
    ['When', 'extra', c => when(c.created_at)],
];
const TOOLS = [
    ['Tool', null, t => [t.tool, t.model && ` ${t.model}`]],
    ['Free quota', null, t => t.status === 'available' ? state('done', 'good', 'Available') : t.status === 'exhausted' ? state('pending', 'wait', 'Used up') : 'Unknown'],
    ['Free again', null, t => t.reset_at ? when(t.reset_at) : ''],
    ['Reported', 'extra', t => when(t.last_checked)],
];

const open = new Set();       // the finished tasks that somebody unfolded stay unfolded
function projects(tasks) {
    return [...new Set(tasks.map(t => t.project_id))].sort().map(name => {
        const all = tasks.filter(t => t.project_id === name), done = all.filter(t => FINISHED.includes(t.status)), busy = all.filter(t => !done.includes(t));
        const more = done.length > 0 && h('details', { open: open.has(name) }, h('summary', {}, `${plural(done.length, 'finished task')}`), table(done, TASKS));
        if (more) more.addEventListener('toggle', () => more.open ? open.add(name) : open.delete(name));
        return h('section', {}, h('h3', {}, name), busy.length ? table(busy, TASKS) : h('p', { class: 'none' }, 'Nothing is open.'), more);
    });
}

function page(data) {
    const count = kinds => data.tasks.filter(t => kinds.includes(t.status)).length, calls = data.models.reduce((n, m) => n + m.calls, 0);
    const failed = data.models.reduce((n, m) => n + m.failed, 0), need = count(NEEDS_YOU);
    const facts = [['Team', data.swarm_enabled ? 'On' : 'Off'], ['Waiting', count(WAITING)], ['Working', count(['in_progress'])], ['Need you', need],
        ['Finished', count(FINISHED)], ['Model calls in 24 h', calls.toLocaleString()], ['Failed calls', calls ? `${Math.round(100 * failed / calls)}%` : '0%']];
    return [
        h('dl', { class: 'sum' }, facts.map(([name, value]) => h('div', { class: name === 'Need you' && need ? 'need' : null }, h('dt', {}, name), h('dd', {}, String(value))))),
        h('h2', {}, 'Tasks'), data.tasks.length ? projects(data.tasks) : h('p', { class: 'none' }, 'There are no tasks yet.'),
        h('h2', {}, 'Models in the last 24 hours'), h('p', {}, 'Free models are often busy or out of quota. The team then asks the next one, so failed calls are normal.'),
        data.models.length ? table(data.models, MODELS) : h('p', { class: 'none' }, 'No model was asked in the last 24 hours.'),
        h('h2', {}, 'Latest calls'), data.calls.length ? table(data.calls, CALLS) : h('p', { class: 'none' }, 'No model was asked yet.'),
        data.tools.length > 0 && [h('h2', {}, 'Coding tools'), h('p', {}, 'What tools that take tasks over MCP said about their quota.'), table(data.tools, TOOLS)],
        h('p', { class: 'sync' }, 'Read only. This page looks for news every 5 seconds.'),
    ].flat().filter(Boolean);
}

let shown = '', drawn = 0;
async function refresh() {
    const offline = document.getElementById('offline');
    try {
        const response = await fetch('/dashboard/data');
        if (!response.ok) throw new Error(`The server answered with ${response.status}. Trying again.`);
        const text = await response.text();
        // Drawn again only when something changed, or once a minute for the times. So a marked text or a link in use stays.
        if (text !== shown || Date.now() - drawn > 60000) {
            document.getElementById('status').replaceChildren(...page(JSON.parse(text)));
            [shown, drawn] = [text, Date.now()];
        }
        offline.hidden = true;
    } catch (e) {
        offline.textContent = e instanceof TypeError ? 'No connection to the server. Trying again.' : e.message;
        offline.hidden = false;
    }
}
async function watch() {
    if (!document.hidden) await refresh();
    setTimeout(watch, 5000);
}
document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
watch();
