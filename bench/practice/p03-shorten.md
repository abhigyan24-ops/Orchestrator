title: Shorten a text for a preview
level: easy
language: javascript

Add `shorten(text, limit)` to `lib/preview.js` and export it.

- Every run of spaces and line breaks becomes one space, and there is none at the start or the end.
- A text with at most `limit` characters after that is returned as it is.
- A longer one ends with `…`. The result, with that sign, has at most `limit` characters.
- It is cut between two words, and there is no space, comma or full stop in front of the `…`. Only when not even the first word fits is that word cut.
=== start: lib/preview.js
'use strict';

module.exports = {};
=== solution: lib/preview.js
'use strict';

function shorten(text, limit) {
    const clean = text.replace(/\s+/g, ' ').trim();
    if (clean.length <= limit) return clean;
    const room = limit - 1;
    let end = clean.lastIndexOf(' ', room);
    const cut = end > 0 ? clean.slice(0, end) : clean.slice(0, room);
    return cut.replace(/[ ,.]+$/, '') + '…';
}

module.exports = { shorten };
=== hidden: preview.test.js
const test = require('node:test');
const assert = require('node:assert');
const { shorten } = require('../lib/preview.js');

test('short texts stay', () => {
    assert.equal(shorten('one two', 7), 'one two');
    assert.equal(shorten('  one \n\n two ', 7), 'one two');
    assert.equal(shorten('', 5), '');
});
test('cut between words', () => {
    assert.equal(shorten('one two three', 12), 'one two…');
    assert.equal(shorten('one two three', 8), 'one two…');
    assert.equal(shorten('one two three', 7), 'one…');
});
test('no comma or full stop in front', () => {
    assert.equal(shorten('one, two three', 9), 'one, two…');
    assert.equal(shorten('one, two three', 6), 'one…');
    assert.equal(shorten('Stop. Now go home', 7), 'Stop…');
});
test('a long first word', () => assert.equal(shorten('abcdefghij klm', 5), 'abcd…'));
