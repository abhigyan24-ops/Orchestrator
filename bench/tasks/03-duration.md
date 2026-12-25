title: Show a duration in words
level: easy
language: javascript

Add and export a function `formatDuration(seconds)` in `lib/time.js`.

- It uses days, hours, minutes and seconds: `3661` gives `"1 hour, 1 minute, 1 second"`.
- Units that are zero are left out: `3600` gives `"1 hour"`.
- The plural has an s: `"2 days, 3 hours"`.
- Fractions are cut off: `59.9` gives `"59 seconds"`.
- `0` gives `"0 seconds"`. A negative number, or a value that is not a finite number, throws a `RangeError`.
=== start: lib/time.js
'use strict';

function minutes(n) {
    return n * 60;
}

module.exports = { minutes };
=== solution: lib/time.js
'use strict';

function minutes(n) {
    return n * 60;
}

function formatDuration(seconds) {
    if (!Number.isFinite(seconds) || seconds < 0) throw new RangeError('A duration is a number from 0 up.');
    let rest = Math.floor(seconds);
    const parts = [];
    for (const [name, size] of [['day', 86400], ['hour', 3600], ['minute', 60], ['second', 1]]) {
        const count = Math.floor(rest / size);
        rest -= count * size;
        if (count) parts.push(`${count} ${name}${count === 1 ? '' : 's'}`);
    }
    return parts.join(', ') || '0 seconds';
}

module.exports = { minutes, formatDuration };
=== hidden: duration.test.js
const test = require('node:test');
const assert = require('node:assert');
const { formatDuration, minutes } = require('../lib/time.js');

test('all units', () => {
    assert.equal(formatDuration(3661), '1 hour, 1 minute, 1 second');
    assert.equal(formatDuration(2 * 86400 + 3 * 3600), '2 days, 3 hours');
    assert.equal(formatDuration(90061), '1 day, 1 hour, 1 minute, 1 second');
});
test('zero units are left out', () => assert.equal(formatDuration(3600), '1 hour'));
test('fractions', () => {
    assert.equal(formatDuration(59.9), '59 seconds');
    assert.equal(formatDuration(0.5), '0 seconds');
});
test('zero', () => assert.equal(formatDuration(0), '0 seconds'));
test('wrong values', () => {
    for (const value of [-1, NaN, Infinity, '5']) assert.throws(() => formatDuration(value), RangeError);
});
test('the old function is still there', () => assert.equal(minutes(2), 120));
