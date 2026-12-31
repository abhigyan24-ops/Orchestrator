title: Print a table as text
level: medium
language: javascript

Add `table(rows, columns)` to `lib/table.js` and export it. `rows` is an array of objects, `columns` an array of names. It returns the lines of the table, joined with `\n`:

```
name  | price
------|------
Pen   |   1.5
Mouse |    20
```

- The first line has the names of the columns, the second one the line of `-` and `|` as shown.
- Every column is as wide as its longest entry or its name. Columns are separated by ` | `, and no line ends with spaces.
- A column whose values are all numbers is aligned to the right, with its name. All others are aligned to the left. Missing values (`undefined` or `null`) are shown as empty and do not change the alignment. A column without any value is aligned to the left.
- Without rows, only the first two lines appear.
=== start: lib/table.js
'use strict';

module.exports = {};
=== solution: lib/table.js
'use strict';

function table(rows, columns) {
    const text = v => v === undefined || v === null ? '' : String(v);
    const parts = columns.map(name => {
        const values = rows.map(r => r[name]).filter(v => v !== undefined && v !== null);
        const right = values.length > 0 && values.every(v => typeof v === 'number');
        const width = Math.max(name.length, ...values.map(v => String(v).length));
        return { name, right, width };
    });
    const line = get => parts.map(p => p.right ? get(p.name).padStart(p.width) : get(p.name).padEnd(p.width)).join(' | ').trimEnd();
    return [line(n => n), parts.map(p => '-'.repeat(p.width)).join('-|-'), ...rows.map(r => line(n => text(r[n])))].join('\n');
}

module.exports = { table };
=== hidden: table.test.js
const test = require('node:test');
const assert = require('node:assert');
const { table } = require('../lib/table.js');

test('example', () => assert.equal(table([{ name: 'Pen', price: 1.5 }, { name: 'Mouse', price: 20 }], ['name', 'price']),
    'name  | price\n------|------\nPen   |   1.5\nMouse |    20'));
test('without rows', () => assert.equal(table([], ['a', 'long']), 'a | long\n--|-----'));
test('missing values', () => {
    assert.equal(table([{ a: 1 }, { a: null }, {}, { a: 100 }], ['a']), '  a\n---\n  1\n\n\n100');
    assert.equal(table([{ b: 'x' }], ['none', 'b']), 'none | b\n-----|--\n     | x');
});
test('mixed columns are aligned to the left', () => assert.equal(table([{ a: 1, b: 2 }, { a: 'two', b: 3 }], ['a', 'b']), 'a   | b\n----|--\n1   | 2\ntwo | 3'));
test('zero and false are values', () => assert.equal(table([{ a: 0, b: false }], ['a', 'b']), 'a | b\n--|------\n0 | false'));
test('no spaces at the end', () => assert.ok(table([{ a: 'x', b: 'long' }, { a: 'y', b: 's' }], ['a', 'b']).split('\n').every(l => l === l.trimEnd())));
