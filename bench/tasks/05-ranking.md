title: Fix the order of a high score list
level: easy
language: javascript

`topScores(scores, count)` in `lib/ranking.js` should return the highest numbers first. With `[9, 100, 25]` it returns a wrong order. After a call, the list that was passed in has also changed its order, which breaks another page.

Fix both. Without `count` it returns the best 3.
=== start: lib/ranking.js
'use strict';

function topScores(scores, count = 3) {
    return scores.sort().reverse().slice(0, count);
}

module.exports = { topScores };
=== solution: lib/ranking.js
'use strict';

function topScores(scores, count = 3) {
    return [...scores].sort((a, b) => b - a).slice(0, count);
}

module.exports = { topScores };
=== hidden: ranking.test.js
const test = require('node:test');
const assert = require('node:assert');
const { topScores } = require('../lib/ranking.js');

test('numbers, not words', () => assert.deepEqual(topScores([9, 100, 25]), [100, 25, 9]));
test('negative numbers', () => assert.deepEqual(topScores([-5, 3, -10, 0], 4), [3, 0, -5, -10]));
test('the list stays as it was', () => {
    const scores = [1, 3, 2];
    topScores(scores, 2);
    assert.deepEqual(scores, [1, 3, 2]);
});
test('count', () => {
    assert.deepEqual(topScores([1, 2, 3, 4]), [4, 3, 2]);
    assert.deepEqual(topScores([1, 2, 3, 4], 1), [4]);
    assert.deepEqual(topScores([], 2), []);
});
