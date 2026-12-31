title: Read and change data by a path
level: hard
language: javascript

`lib/path.js` has `get(data, path)`, which only knows names with dots. Extend it and add `set`. A path looks like `users[0].name` or `["odd key"].x`:

- Names are separated by dots. `[0]` is a place in an array, `[-1]` the last one, `[-2]` the one before it. `["..."]` is a name with any signs, in which `\"` means `"` and `\\` means `\`.
- `get(data, path, fallback)` returns `fallback` when any part is missing. A value that is there is returned as it is, also `null`, `0` or `undefined`. Only own properties count, so `toString` is missing. An empty path is the data itself.
- `set(data, path, value)` returns a changed copy. `data` stays as it is, and parts that did not change are the same objects as before. What is missing is created: an array for a number in brackets, otherwise an object. A negative place outside of the array throws `RangeError`.
- When a part on the way is a text, a number or a boolean, `get` treats what follows as missing, and `set` throws `TypeError`. `null` and `undefined` count as missing for both.
- A path that is not well formed throws `SyntaxError` in both, for example `a..b`, `a[`, `a[x]`, `.a`, `a.` or `a[0]b`.
- `set` refuses the names `__proto__`, `constructor` and `prototype` with a `TypeError`.
=== start: lib/path.js
'use strict';

function get(data, path) {
    return path.split('.').reduce((value, name) => value[name], data);
}

module.exports = { get };
=== solution: lib/path.js
'use strict';

function parse(path) {
    const parts = [];
    const wrong = () => { throw new SyntaxError(`Not a path: ${path}`); };
    let i = 0;
    while (i < path.length) {
        const rest = path.slice(i);
        let m;
        if ((m = /^\[(-?\d+)\]/.exec(rest))) parts.push(Number(m[1]));
        else if ((m = /^\["((?:[^"\\]|\\["\\])*)"\]/.exec(rest))) parts.push(m[1].replace(/\\(["\\])/g, '$1'));
        else if ((m = (i === 0 ? /^()([^.[\]"]+)/ : /^(\.)([^.[\]"]+)/).exec(rest))) parts.push(m[2]);
        else wrong();
        i += m[0].length;
    }
    return parts;
}

const missing = value => value === null || value === undefined;

function get(data, path, fallback) {
    let value = data;
    for (const part of parse(path)) {
        if (missing(value) || typeof value !== 'object') return fallback;
        const key = typeof part === 'number' && part < 0 && Array.isArray(value) ? value.length + part : part;
        if (typeof part === 'number' && !Array.isArray(value)) return fallback;
        if (!Object.hasOwn(value, key)) return fallback;
        value = value[key];
    }
    return value;
}

function set(data, path, value) {
    const parts = parse(path);
    if (parts.some(p => ['__proto__', 'constructor', 'prototype'].includes(p))) throw new TypeError('This name is not allowed');
    const change = (current, n) => {
        if (n === parts.length) return value;
        const part = parts[n];
        if (missing(current)) current = typeof part === 'number' ? [] : {};
        else if (typeof current !== 'object') throw new TypeError(`There is a value in the way at ${n}`);
        const copy = Array.isArray(current) ? [...current] : { ...current };
        let key = part;
        if (typeof part === 'number' && part < 0) {
            key = (Array.isArray(copy) ? copy.length : 0) + part;
            if (key < 0) throw new RangeError('Outside of the array');
        }
        copy[key] = change(Object.hasOwn(current, key) ? current[key] : undefined, n + 1);
        return copy;
    };
    return change(data, 0);
}

module.exports = { get, set };
=== hidden: path.test.js
const test = require('node:test');
const assert = require('node:assert');
const { get, set } = require('../lib/path.js');
const data = () => ({ users: [{ name: 'Ann', age: 0 }, { name: 'Bo', tags: null }], 'odd key': { 'a"b\\': 1 }, on: false });

test('get', () => {
    const d = data();
    assert.equal(get(d, 'users[0].name'), 'Ann');
    assert.equal(get(d, 'users[-1].name'), 'Bo');
    assert.equal(get(d, '["odd key"]["a\\"b\\\\"]'), 1);
    assert.equal(get(d, ''), d);
});
test('fallback only for what is missing', () => {
    const d = { ...data(), u: undefined };
    assert.equal(get(d, 'users[0].age', 5), 0);
    assert.equal(get(d, 'users[1].tags', 5), null);
    assert.equal(get(d, 'u', 5), undefined);
    for (const p of ['users[5].name', 'users[-3]', 'nope.x', 'users[1].tags.x', 'on.x', 'users[0].name.length', 'toString']) assert.equal(get(d, p, 5), 5, p);
});
test('set copies only the way', () => {
    const d = data(), e = set(d, 'users[-1].name', 'Cy');
    assert.equal(e.users[1].name, 'Cy');
    assert.deepEqual(d, data());
    assert.equal(e.users[0], d.users[0]);
    assert.equal(e['odd key'], d['odd key']);
    assert.ok(Array.isArray(e.users));
});
test('set creates', () => {
    assert.deepEqual(set({}, 'a[0].b', 1), { a: [{ b: 1 }] });
    assert.deepEqual(set({ a: null }, 'a.b', 1), { a: { b: 1 } });
    assert.deepEqual(set(undefined, '[0]', 1), [1]);
    assert.equal(set({ a: 1 }, '', 7), 7);
});
test('set refuses', () => {
    assert.throws(() => set({ a: [1] }, 'a[-2]', 0), RangeError);
    assert.throws(() => set({ a: 'text' }, 'a.b', 0), TypeError);
    for (const p of ['__proto__.x', 'constructor.prototype.x', '["__proto__"].x']) assert.throws(() => set({}, p, 1), TypeError, p);
    assert.equal({}.x, undefined);
});
test('wrong paths', () => {
    for (const p of ['a..b', 'a[', 'a[x]', '.a', 'a.', 'a[0]b', 'a]', '["a]', '[]', 'a[1.5]']) {
        assert.throws(() => get({ a: 1 }, p), SyntaxError, p);
        assert.throws(() => set({ a: 1 }, p, 1), SyntaxError, p);
    }
});
