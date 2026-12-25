title: Run jobs in the right order
level: hard
language: javascript

Write and export `runJobs(jobs, options)` in `lib/pipeline.js`. Put the check of the plan into `lib/plan.js`, which exports `check(jobs)`.

`jobs` is an object from a name to `{ needs: [names], run: async function }`. `needs` may be missing.

`check(jobs)` throws an `Error` before anything runs:
- when a job needs an unknown one. The message contains both names.
- when jobs need each other in a circle. The error has an attribute `cycle`: the names in the circle, each needing the next one, with the first name repeated at the end, for example `['a', 'b', 'a']`. Any of its jobs may come first. Jobs that only lead to the circle are not part of it.
- A long chain of 20,000 jobs must not overflow the stack.

`runJobs`:
- A job starts as soon as everything it needs has succeeded and a place is free. At most `options.limit` jobs (default 4) run at once. When several could start, they start in the order of `jobs`.
- `run(results)` gets an object with the results of the jobs named in its `needs`, and nothing else.
- When a job fails, everything that needs it, directly or through others, is skipped. Independent jobs go on.
- `run` may throw directly or return a plain value.
- `options.timeout` in milliseconds: a job that takes longer fails with an error whose message contains `timeout`. Its place is then free. What it returns later is ignored, and an error that it throws later must not crash the program. Timers must not stay behind when a job is done.
- The returned promise resolves when nothing runs or waits any more, and never rejects because of a failed job. The result is an object from every name, in the order of `jobs`, to `{ status: 'done', value }`, `{ status: 'failed', error }` or `{ status: 'skipped', because }`, where `because` is the name of the failed job that started it. When there are several, it is the one that comes first in `jobs`.
- When the plan is wrong, the promise rejects with the error of `check`.
=== start: lib/pipeline.js
'use strict';

module.exports = {};
=== solution: lib/plan.js
'use strict';

function check(jobs) {
    const has = name => Object.hasOwn(jobs, name);
    const state = new Map();
    for (const name of Object.keys(jobs)) for (const need of jobs[name].needs || []) if (!has(need)) throw new Error(`${name} needs ${need}, which does not exist.`);
    for (const start of Object.keys(jobs)) {
        if (state.has(start)) continue;
        const path = [[start, 0]];
        state.set(start, 'open');
        while (path.length) {
            const top = path[path.length - 1], needs = jobs[top[0]].needs || [];
            if (top[1] === needs.length) {
                state.set(top[0], 'fine');
                path.pop();
                continue;
            }
            const next = needs[top[1]++];
            if (state.get(next) === 'open') {
                const names = path.map(p => p[0]), cycle = [...names.slice(names.indexOf(next)), next];
                throw Object.assign(new Error(`Jobs need each other: ${cycle.join(' > ')}`), { cycle });
            }
            if (!state.has(next)) {
                state.set(next, 'open');
                path.push([next, 0]);
            }
        }
    }
}

module.exports = { check };
=== solution: lib/pipeline.js
'use strict';

const { check } = require('./plan.js');

function timed(work, ms) {
    if (!ms) return work;
    let timer;
    const late = new Promise((_, reject) => { timer = setTimeout(() => reject(new Error(`timeout after ${ms} ms`)), ms); });
    return Promise.race([work, late]).finally(() => clearTimeout(timer));
}

async function runJobs(jobs, { limit = 4, timeout = 0 } = {}) {
    check(jobs);
    const names = Object.keys(jobs), order = new Map(names.map((n, i) => [n, i])), done = new Map(), started = new Set();
    let running = 0;
    await new Promise(resolve => {
        const next = () => {
            for (const name of names) {
                if (running >= limit) break;
                const needs = jobs[name].needs || [];
                if (started.has(name) || !needs.every(n => done.get(n)?.status === 'done')) continue;
                started.add(name);
                running++;
                const input = Object.fromEntries(needs.map(n => [n, done.get(n).value]));
                const work = (async () => jobs[name].run(input))();
                timed(work, timeout).then(value => done.set(name, { status: 'done', value }), error => done.set(name, { status: 'failed', error }))
                    .then(() => { running--; next(); });
            }
            if (!running) resolve();
        };
        next();
    });
    // Everything without a result waits for a failed job. Follow each failure, in order, to what needs it.
    const users = new Map(names.map(n => [n, []]));
    for (const name of names) for (const need of jobs[name].needs || []) users.get(need).push(name);
    for (const name of names.filter(n => done.get(n)?.status === 'failed')) {
        const queue = [name];
        while (queue.length) for (const user of users.get(queue.pop())) {
            if (done.has(user)) continue;
            done.set(user, { status: 'skipped', because: name });
            queue.push(user);
        }
    }
    return Object.fromEntries(names.sort((a, b) => order.get(a) - order.get(b)).map(n => [n, done.get(n)]));
}

module.exports = { runJobs };
=== hidden: pipeline.test.js
const test = require('node:test');
const assert = require('node:assert');
// The task does not say in which form it is exported, so both count.
const pipeline = require('../lib/pipeline.js'), plan = require('../lib/plan.js');
const runJobs = pipeline.runJobs || pipeline, check = plan.check || plan;

const wait = ms => new Promise(resolve => setTimeout(resolve, ms));

test('order and results', async () => {
    const seen = [];
    const result = await runJobs({
        c: { needs: ['a', 'b'], run: async r => { seen.push(r); return r.a + r.b; } },
        a: { run: async () => 1 },
        b: { needs: ['a'], run: r => r.a + 1 },
    });
    assert.deepEqual(result, { c: { status: 'done', value: 3 }, a: { status: 'done', value: 1 }, b: { status: 'done', value: 2 } });
    assert.deepEqual(Object.keys(result), ['c', 'a', 'b']);
    assert.deepEqual(seen, [{ a: 1, b: 2 }]);
});
test('limit and order of the start', async () => {
    let now = 0, most = 0;
    const started = [], jobs = {};
    for (const name of ['j1', 'j2', 'j3', 'j4', 'j5', 'j6']) jobs[name] = { run: async () => { started.push(name); most = Math.max(most, ++now); await wait(15); now--; } };
    await runJobs(jobs, { limit: 2 });
    assert.equal(most, 2);
    assert.deepEqual(started, Object.keys(jobs));
    most = 0;
    await runJobs(jobs);
    assert.equal(most, 4);
});
test('a job starts as soon as it can', async () => {
    const log = [];
    await runJobs({ slow: { run: async () => { await wait(120); log.push('slow'); } }, quick: { run: async () => {} }, after: { needs: ['quick'], run: async () => { log.push('after'); } } });
    assert.deepEqual(log, ['after', 'slow']);
});
test('failures', async () => {
    const boom = new Error('boom'), ran = [];
    const result = await runJobs({
        last: { needs: ['middle'], run: () => ran.push('last') },
        middle: { needs: ['bad'], run: () => ran.push('middle') },
        bad: { run: () => { throw boom; } },
        other: { run: async () => 'fine' },
    });
    assert.deepEqual(result.bad, { status: 'failed', error: boom });
    assert.deepEqual(result.middle, { status: 'skipped', because: 'bad' });
    assert.deepEqual(result.last, { status: 'skipped', because: 'bad' });
    assert.deepEqual(result.other, { status: 'done', value: 'fine' });
    assert.deepEqual(Object.keys(result), ['last', 'middle', 'bad', 'other']);
    assert.deepEqual(ran, []);
});
test('the first of several failures', async () => {
    const result = await runJobs({
        x: { needs: ['late', 'early'], run: () => 1 },
        late: { run: async () => { await wait(30); throw new Error('l'); } },
        early: { run: async () => { throw new Error('e'); } },
    });
    assert.deepEqual(result.x, { status: 'skipped', because: 'late' });
});
test('unknown jobs', async () => {
    let ran = false;
    const jobs = { a: { run: () => { ran = true; } }, build: { needs: ['toString'], run: () => {} } };
    assert.throws(() => check(jobs), e => e.message.includes('build') && e.message.includes('toString'));
    await assert.rejects(async () => runJobs(jobs), /build/);
    assert.equal(ran, false);
});
test('circles', () => {
    const run = () => {};
    const jobs = { start: { needs: ['a'], run }, a: { needs: ['ok', 'b'], run }, b: { needs: ['c'], run }, c: { needs: ['a'], run }, ok: { run } };
    assert.throws(() => check(jobs), e => {
        assert.equal(e.cycle.length, 4);
        assert.equal(e.cycle[0], e.cycle[3]);
        assert.deepEqual([...new Set(e.cycle)].sort(), ['a', 'b', 'c']);
        for (let i = 0; i < 3; i++) assert.ok(jobs[e.cycle[i]].needs.includes(e.cycle[i + 1]));
        return true;
    });
    assert.throws(() => check({ self: { needs: ['self'], run } }), e => { assert.deepEqual(e.cycle, ['self', 'self']); return true; });
    check({ top: { needs: ['l', 'r'], run }, l: { needs: ['base'], run }, r: { needs: ['base'], run }, base: { run } });
});
test('a long chain', () => {
    const jobs = {};
    for (let i = 0; i < 20000; i++) jobs['j' + i] = { needs: i < 19999 ? ['j' + (i + 1)] : [], run: () => {} };
    check(jobs);
});
test('timeout', async () => {
    const result = await runJobs({
        slow: { run: async () => { await wait(80); throw new Error('much later'); } },
        next: { run: async () => 'ran' },
        user: { needs: ['slow'], run: () => 1 },
    }, { limit: 1, timeout: 25 });
    assert.equal(result.slow.status, 'failed');
    assert.match(result.slow.error.message, /timeout/);
    assert.deepEqual(result.next, { status: 'done', value: 'ran' });
    assert.deepEqual(result.user, { status: 'skipped', because: 'slow' });
    await wait(100);
    assert.equal(result.slow.status, 'failed');
});
test('no timer stays behind', async () => {
    await runJobs({ a: { run: async () => 1 } }, { timeout: 60000 });
    assert.equal(process.getActiveResourcesInfo().filter(x => x === 'Timeout').length, 0);
});
test('no jobs', async () => assert.deepEqual(await runJobs({}), {}));
