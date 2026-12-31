title: Read lines of a CSV file
level: medium
language: javascript

`parseCsv(text)` in `lib/csv.js` splits at every comma and line break. Exports from a spreadsheet break it. Return an array of rows, each an array of texts, by these rules:

- A field may stand in double quotes. Then commas and line breaks in it belong to the field, and two double quotes in a row mean one.
- Lines end with `\n` or `\r\n`. A line break at the end of the text does not add a row.
- Spaces belong to the field. Empty fields are empty texts, also at the end of a line.
- An empty text gives no rows. A line without any character in the middle of the text is a row with one empty field.
- A quoted field that is never closed throws an `Error` whose message contains the number of the line on which it starts, counted from 1.
=== start: lib/csv.js
'use strict';

function parseCsv(text) {
    return text.split('\n').map(line => line.split(','));
}

module.exports = { parseCsv };
=== solution: lib/csv.js
'use strict';

function parseCsv(text) {
    const rows = [];
    let row = [], field = '', line = 1, i = 0, open = 0, any = false;
    const endRow = () => { row.push(field); rows.push(row); row = []; field = ''; any = false; };
    while (i < text.length) {
        const c = text[i];
        if (open) {
            if (c === '"' && text[i + 1] === '"') { field += '"'; i += 2; continue; }
            if (c === '"') open = 0;
            else { field += c; if (c === '\n') line++; }
        } else if (c === '"' && field === '') { open = line; any = true; }
        else if (c === ',') { row.push(field); field = ''; any = true; }
        else if (c === '\n' || (c === '\r' && text[i + 1] === '\n')) { if (c === '\r') i++; endRow(); line++; }
        else { field += c; any = true; }
        i++;
    }
    if (open) throw new Error(`The quoted field that starts on line ${open} is never closed`);
    if (any) endRow();
    return rows;
}

module.exports = { parseCsv };
=== hidden: csv.test.js
const test = require('node:test');
const assert = require('node:assert');
const { parseCsv } = require('../lib/csv.js');

test('simple rows', () => assert.deepEqual(parseCsv('a,b\nc,d'), [['a', 'b'], ['c', 'd']]));
test('line ends', () => {
    assert.deepEqual(parseCsv('a,b\r\nc,d\r\n'), [['a', 'b'], ['c', 'd']]);
    assert.deepEqual(parseCsv('a\n\nb\n'), [['a'], [''], ['b']]);
});
test('empty', () => {
    assert.deepEqual(parseCsv(''), []);
    assert.deepEqual(parseCsv('a,,\n,'), [['a', '', ''], ['', '']]);
    assert.deepEqual(parseCsv('""'), [['']]);
});
test('quotes', () => {
    assert.deepEqual(parseCsv('"a,b",c'), [['a,b', 'c']]);
    assert.deepEqual(parseCsv('"say ""hi""",x'), [['say "hi"', 'x']]);
    assert.deepEqual(parseCsv('"one\ntwo",3\n4,5'), [['one\ntwo', '3'], ['4', '5']]);
});
test('spaces stay', () => assert.deepEqual(parseCsv(' a , b'), [[' a ', ' b']]));
test('never closed', () => {
    assert.throws(() => parseCsv('a,b\n"c,d'), /2/);
    assert.throws(() => parseCsv('"a\nb",c\nd,"e\nf'), /3/);
});
