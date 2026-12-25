title: Repeat a call that fails
level: medium
language: javascript

Write and export `retry(action, options)` in `lib/retry.js`. It calls the async function `action(attempt)`, with `attempt` counted from 1, and returns what it returns.

Options, all optional:
- `attempts` (default 3): how often it is called at most.
- `delay` (default 100): milliseconds before the second attempt. Every further wait is twice as long as the one before.
- `maxDelay` (default 1000): no wait is longer than this.
- `shouldRetry(error)`: when it returns false, the error is thrown at once.
- `sleep(ms)`: an async function used for waiting. By default a real timer.

An error may carry a number `retryAfter` in milliseconds. That wait is then used instead, also when it is longer than `maxDelay`. The doubling of later waits goes on as if the normal wait had been used. After the last attempt the last error is thrown, without waiting first. `action` may also throw directly instead of returning a promise. `attempts` below 1 rejects with a `RangeError` and never calls `action`.
=== start: lib/retry.js
'use strict';

module.exports = {};
=== solution: lib/retry.js
'use strict';

const timer = ms => new Promise(resolve => setTimeout(resolve, ms));

async function retry(action, { attempts = 3, delay = 100, maxDelay = 1000, shouldRetry = () => true, sleep = timer } = {}) {
    if (!(attempts >= 1)) throw new RangeError('At least one attempt is needed.');
    for (let attempt = 1; ; attempt++) {
        try {
            return await action(attempt);
        } catch (error) {
            if (attempt >= attempts || !shouldRetry(error)) throw error;
            const wait = typeof error?.retryAfter === 'number' ? error.retryAfter : Math.min(maxDelay, delay * 2 ** (attempt - 1));
            await sleep(wait);
        }
    }
}

module.exports = { retry };
=== hidden: retry.test.js
const test = require('node:test');
const assert = require('node:assert');
// The task does not say in which form it is exported, so both count.
const lib = require('../lib/retry.js');
const retry = lib.retry || lib;

function failing(times, make = n => new Error('no ' + n)) {
    const calls = [];
    return { calls, action: async n => { calls.push(n); if (calls.length <= times) throw make(calls.length); return 'ok'; } };
}
function sleeper() {
    const waits = [];
    return { waits, sleep: async ms => { waits.push(ms); } };
}

test('works at once', async () => {
    const { calls, action } = failing(0), { waits, sleep } = sleeper();
    assert.equal(await retry(action, { sleep }), 'ok');
    assert.deepEqual([calls, waits], [[1], []]);
});
test('waits twice as long each time, up to the limit', async () => {
    const { calls, action } = failing(5), { waits, sleep } = sleeper();
    assert.equal(await retry(action, { attempts: 6, delay: 100, maxDelay: 500, sleep }), 'ok');
    assert.deepEqual(calls, [1, 2, 3, 4, 5, 6]);
    assert.deepEqual(waits, [100, 200, 400, 500, 500]);
});
test('gives up with the last error and does not wait', async () => {
    const { calls, action } = failing(9), { waits, sleep } = sleeper();
    await assert.rejects(retry(action, { sleep }), /no 3/);
    assert.deepEqual([calls.length, waits], [3, [100, 200]]);
});
test('retryAfter', async () => {
    const { action } = failing(3, n => Object.assign(new Error('x'), n === 2 ? { retryAfter: 5000 } : {})), { waits, sleep } = sleeper();
    await retry(action, { attempts: 4, sleep });
    assert.deepEqual(waits, [100, 5000, 400]);
});
test('retryAfter 0', async () => {
    const { action } = failing(1, () => Object.assign(new Error('x'), { retryAfter: 0 })), { waits, sleep } = sleeper();
    await retry(action, { sleep });
    assert.deepEqual(waits, [0]);
});
test('shouldRetry', async () => {
    const { calls, action } = failing(9), { waits, sleep } = sleeper();
    await assert.rejects(retry(action, { sleep, shouldRetry: e => e.message !== 'no 2' }), /no 2/);
    assert.deepEqual([calls.length, waits], [2, [100]]);
});
test('a direct throw', async () => {
    let n = 0;
    assert.equal(await retry(() => { if (++n < 2) throw new Error('x'); return 7; }, { sleep: async () => {} }), 7);
});
test('no attempts', async () => {
    let called = false;
    await assert.rejects(async () => retry(() => { called = true; }, { attempts: 0 }), RangeError);
    assert.equal(called, false);
});
test('the real timer', async () => {
    const { action } = failing(1);
    assert.equal(await retry(action, { delay: 1 }), 'ok');
});
