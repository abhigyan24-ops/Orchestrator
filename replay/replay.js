'use strict';

// Plays recording.json. There is no server behind this page, so it can be hosted anywhere.

const $ = id => document.getElementById(id);

// Text is always added as text, never as HTML: most of it was written by language models.
function h(tag, props = {}, ...children) {
    const el = document.createElement(tag);
    for (const [key, value] of Object.entries(props)) {
        if (value == null || value === false) continue;
        if (key.startsWith('on')) el.addEventListener(key.slice(2), value);
        else if (key === 'class') el.className = value;
        else el.setAttribute(key, value === true ? '' : value);
    }
    el.append(...children.flat(3).filter(c => c != null && c !== false));
    return el;
}
const link = (url, text) => /^https:\/\//.test(url || '') ? h('a', { href: url, rel: 'noopener' }, text) : null;
const plural = (n, word) => `${n.toLocaleString('en')} ${word}${n === 1 ? '' : 's'}`;

function clock(seconds) {
    if (seconds < 60) return `${seconds} s`;
    const minutes = Math.round(seconds / 60);
    return minutes < 60 ? `${minutes} min` : `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

const FIXED = { you: 'You asked', head: 'The project head answered', note: 'Note', approved: 'You approved the plan' };
const titleOf = (s, steps) => s.kind === 'you' && steps.indexOf(s) > 0 ? 'You replied' : FIXED[s.kind] || s.title;
const RESULT = { done: 'Merged', pending: 'Waits for a person', cancelled: 'Cancelled', failed: 'Failed', tests_failed: 'Not good enough' };

// What a step means for the job. The words come from the recording, so they are looked at and not trusted.
function mood(step) {
    if (step.kind === 'problem' || /\b(failed|rejected|fails)\b/i.test(step.title || '')) return 'bad';
    if (step.kind === 'approved' || /\b(passed|passes|approved|merged)\b/i.test(step.title || '')) return 'good';
    return { you: 'person', note: 'person', request: 'person' }[step.kind] || 'work';
}
const MARK = {
    bad: 'M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM7.7 7.7l4.6 4.6M12.3 7.7l-4.6 4.6',
    good: 'M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM7 10.2l2.100 2.100L13.200 8',
    person: 'M10 3.500a3 3 0 1 0 0 6 3 3 0 0 0 0-6zM4 16.500c.5-3 2.800-4.500 6-4.500s5.500 1.500 6 4.500',
    work: 'M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM10 9.900v.2',
};
function icon(name) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg'), path = document.createElementNS(svg.namespaceURI, 'path');
    svg.setAttribute('viewBox', '0 0 20 20');
    svg.setAttribute('class', 'icon');
    path.setAttribute('d', MARK[name]);
    svg.append(path);
    return h('span', { class: 'mark', 'aria-hidden': 'true' }, svg);
}

function diffView(text) {
    return h('pre', { class: 'diff', tabindex: 0 }, text.split('\n').map(line => {
        const kind = /^(\+\+\+|---)/.test(line) ? 'file' : line[0] === '+' ? 'add' : line[0] === '-' ? 'del' : line.startsWith('@@') ? 'at' : '';
        return h('span', { class: kind }, line + '\n');
    }));
}

function player(film) {
    // The last step is the result, so the story has an end.
    const steps = [...film.steps, { kind: 'end', at: film.steps.at(-1).at, title: 'The result' }];
    let now = 0, timer = null, speed = 1;

    const rows = steps.map((s, i) => h('li', { class: mood(s) },
        h('button', { onclick: () => { stop(); go(i); } },
            icon(s.kind === 'end' ? 'good' : mood(s)),
            h('span', { class: 'what' }, titleOf(s, steps)),
            h('small', {}, s.task ? `Task ${s.task}, ` : '', `after ${clock(s.at)}`))));
    const list = h('ol', { class: 'steps', 'aria-label': 'All steps' }, rows);
    const scene = h('section', { class: 'scene', 'aria-label': 'This step' });
    const play = h('button', { class: 'primary', onclick: () => timer ? stop() : start() }, 'Play');
    const back = h('button', { onclick: () => { stop(); go(now - 1); } }, 'Back');
    const next = h('button', { onclick: () => { stop(); go(now + 1); } }, 'Next');
    const count = h('p', { class: 'count', role: 'status' });
    const bar = h('progress', { max: steps.length - 1, value: 0, 'aria-label': 'How far the recording is' });
    const pace = h('select', { 'aria-label': 'Speed', onchange: e => { speed = Number(e.target.value); if (timer) wait(); } },
        [['0.5', 'Slow'], ['1', 'Normal speed'], ['2', 'Fast'], ['4', 'Very fast']].map(([v, t]) => h('option', { value: v, selected: v === '1' }, t)));

    function wait() {
        clearTimeout(timer);
        const s = steps[now], letters = Math.min(700, (s.text || '').length);
        timer = setTimeout(() => {
            if (now + 1 >= steps.length) return stop();
            go(now + 1);
            if (now + 1 >= steps.length) stop(); else wait();
        }, (1800 + letters * 9) / speed);
    }
    function start() {
        if (now + 1 >= steps.length) go(0);
        play.textContent = 'Pause';
        wait();
    }
    function stop() {
        clearTimeout(timer);
        timer = null;
        play.textContent = now + 1 >= steps.length ? 'Play again' : 'Play';
    }

    function go(to) {
        now = Math.max(0, Math.min(steps.length - 1, to));
        rows.forEach((row, i) => {
            row.classList.toggle('later', i > now);
            const button = row.firstChild;
            if (i === now) button.setAttribute('aria-current', 'step'); else button.removeAttribute('aria-current');
        });
        // Only the list moves, never the page under somebody who is reading.
        const row = rows[now];
        list.scrollTop = row.offsetTop - list.clientHeight / 2 + row.offsetHeight / 2;
        scene.replaceChildren(...[draw(steps[now])].flat(3).filter(Boolean));
        scene.className = `scene ${mood(steps[now])}`;
        scene.scrollTop = 0;
        count.textContent = `Step ${now + 1} of ${steps.length}`;
        bar.value = now;
        back.disabled = now === 0;
        next.disabled = now === steps.length - 1;
        if (!timer) play.textContent = next.disabled ? 'Play again' : 'Play';
    }

    function draw(s) {
        if (s.kind === 'end') return theEnd();
        const task = film.tasks[s.task - 1];
        return [
            task && h('p', { class: 'which' }, `Task ${s.task}: ${task.title}`),
            h('h3', {}, icon(mood(s)), h('span', {}, titleOf(s, steps))),
            s.kind === 'approved' && [h('p', {}, `${plural(film.tasks.length, 'task')} went to the team. No developer model was asked before this point.`), plan(false)],
            s.kind === 'pr' && link(s.text, 'Open the pull request on GitHub'),
            s.text && s.kind !== 'pr' && (s.kind === 'code' && s.text.includes('@@') ? diffView(s.text)
                : ['tests', 'checks', 'problem', 'read'].includes(s.kind) ? h('pre', { tabindex: 0 }, s.text) : h('p', { class: 'long' }, s.text)),
            s.calls > 0 && h('p', { class: 'used' }, `So far on the tasks: ${plural(s.calls, 'model call')}, ${plural(s.tokens, 'token')}, ${clock(s.at)}.`),
        ];
    }

    const plan = finished => h('ol', { class: 'tasks' }, film.tasks.map(t => h('li', {},
        h('b', {}, t.title),
        h('span', {}, finished ? RESULT[t.status] || t.status : `Difficulty ${t.difficulty} of 5${t.builds_on.length ? `, builds on task ${t.builds_on.join(' and ')}` : ''}`),
        finished && link(t.pr, 'Pull request'))));

    function theEnd() {
        const merged = film.tasks.filter(t => t.status === 'done').length;
        const bad = film.steps.filter(s => s.task && mood(s) === 'bad').length;
        const fact = (value, name) => h('div', {}, h('dt', {}, name), h('dd', {}, value));
        return [
            h('h3', {}, `${merged} of ${plural(film.tasks.length, 'task')} merged`),
            h('dl', { class: 'facts' }, fact(clock(steps.at(-1).at), 'from the first message'), fact(film.calls.toLocaleString('en'), 'model calls'),
                fact(film.tokens.toLocaleString('en'), 'tokens'), fact(String(bad), bad === 1 ? 'problem on the way' : 'problems on the way')),
            plan(true),
            h('p', {}, `Models that worked on it: ${film.models.join(', ')}.`),
            link(film.repo, 'The project they changed'),
        ];
    }

    document.addEventListener('keydown', e => {
        if (e.altKey || e.ctrlKey || e.metaKey || e.target.closest('select, pre')) return;
        if (e.key === 'ArrowRight') { stop(); go(now + 1); } else if (e.key === 'ArrowLeft') { stop(); go(now - 1); }
    });
    $('player').replaceChildren(
        h('div', { class: 'controls' }, play, back, next, pace, count, bar),
        h('div', { class: 'stage' }, list, scene),
        h('p', { class: 'recorded' }, `Recorded on ${film.recorded}. The arrow keys work too. Long texts are shortened, and private data is removed.`));
    $('player').hidden = false;
    go(0);
}

(async () => {
    try {
        const response = await fetch('recording.json');
        if (response.status === 404) { $('message').textContent = 'There is no recording here yet.'; return; }
        if (!response.ok) throw new Error();
        player(await response.json());
        $('message').hidden = true;
    } catch {
        $('player').hidden = true;
        $('message').textContent = 'The recording could not be loaded. Please reload the page.';
    }
})();
