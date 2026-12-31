title: Conditions and loops for templates
level: hard
language: javascript

`render(template, data)` in `lib/template.js` replaces `{{name}}`. Extend it:

- `{{user.name}}` goes into objects. A missing value, `null` and `undefined` become an empty text. Spaces inside of the braces do not matter.
- Values are made safe for HTML: `&`, `<`, `>`, `"` and `'` become `&amp;`, `&lt;`, `&gt;`, `&quot;` and `&#39;`. `{{{name}}}` puts the value in as it is.
- `{{#if name}}...{{else}}...{{/if}}` shows the first part when the value is true in JavaScript, but an empty array counts as false. The part with `{{else}}` can be left out.
- `{{#each items}}...{{else}}...{{/each}}` repeats the first part for every entry of the array. `{{this}}` is the entry, `{{@index}}` its number from 0. A name is looked up in the entry first and then outside of it. The part with `{{else}}` is for an empty or missing list.
- Blocks can be nested, and `{{else}}` belongs to the innermost one.
- A block that is not closed, or closed by something else, throws an `Error`, and so do a closing tag and an `{{else}}` without a block.
- Text from the data is never read as a template again.
=== start: lib/template.js
'use strict';

function render(template, data) {
    return template.replace(/{{(\w+)}}/g, (_, name) => data[name]);
}

module.exports = { render };
=== solution: lib/template.js
'use strict';

const SAFE = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
const none = v => v === undefined || v === null;

function parse(template) {
    const root = { main: [], other: null }, stack = [{ node: root, list: root.main }];
    let last = 0;
    for (const m of template.matchAll(/\{\{\{\s*([^{}]+?)\s*\}\}\}|\{\{\s*([^{}]+?)\s*\}\}/g)) {
        const top = stack[stack.length - 1];
        if (m.index > last) top.list.push(template.slice(last, m.index));
        last = m.index + m[0].length;
        const tag = m[2];
        if (m[1]) { top.list.push({ value: m[1], raw: true }); continue; }
        const open = /^#(if|each)\s+(.+)$/.exec(tag);
        if (open) {
            const node = { kind: open[1], name: open[2], main: [], other: null };
            top.list.push(node);
            stack.push({ node, list: node.main });
        } else if (tag === 'else') {
            if (stack.length < 2 || top.node.other) throw new Error('An else without a block');
            top.list = top.node.other = [];
        } else if (tag[0] === '/') {
            if (stack.length < 2 || top.node.kind !== tag.slice(1).trim()) throw new Error(`Closed by something else: ${tag}`);
            stack.pop();
        } else if (tag[0] === '#') throw new Error(`Unknown block: ${tag}`);
        else top.list.push({ value: tag });
    }
    if (stack.length > 1) throw new Error(`Not closed: ${stack[stack.length - 1].node.kind}`);
    if (last < template.length) root.main.push(template.slice(last));
    return root.main;
}

function look(name, scopes) {
    const [first, ...rest] = name.split('.');
    let value;
    for (const scope of scopes) {
        if (first === 'this' && 'entry' in scope) { value = scope.entry; break; }
        if (first === '@index' && 'index' in scope) { value = scope.index; break; }
        const own = 'entry' in scope ? scope.entry : scope.data;
        if (!none(own) && typeof own === 'object' && Object.hasOwn(own, first)) { value = own[first]; break; }
    }
    for (const part of rest) value = !none(value) && Object.hasOwn(Object(value), part) ? value[part] : undefined;
    return value;
}

function show(list, scopes) {
    return list.map(node => {
        if (typeof node === 'string') return node;
        const value = look(node.name ?? node.value, scopes);
        if (node.kind === 'if') return show((Array.isArray(value) ? value.length : value) ? node.main : node.other || [], scopes);
        if (node.kind === 'each') {
            if (!Array.isArray(value) || !value.length) return show(node.other || [], scopes);
            return value.map((entry, index) => show(node.main, [{ entry, index }, ...scopes])).join('');
        }
        const text = none(value) ? '' : String(value);
        return node.raw ? text : text.replace(/[&<>"']/g, c => SAFE[c]);
    }).join('');
}

function render(template, data) {
    return show(parse(template), [{ data }]);
}

module.exports = { render };
=== hidden: template.test.js
const test = require('node:test');
const assert = require('node:assert');
const { render } = require('../lib/template.js');

test('values', () => {
    assert.equal(render('Hi {{ name }}, {{user.age}}{{user.x.y}}{{none}}!', { name: 'Ann', user: { age: 0 } }), 'Hi Ann, 0!');
    assert.equal(render('[{{a}}{{b}}]', { a: null, b: false }), '[false]');
});
test('safe and raw', () => {
    assert.equal(render('{{a}} {{{a}}}', { a: `<b a="1">'&` }), `&lt;b a=&quot;1&quot;&gt;&#39;&amp; <b a="1">'&`);
    assert.equal(render('{{a}}', { a: '$& $1' }), '$&amp; $1');
});
test('if', () => {
    const t = '{{#if a}}yes{{else}}no{{/if}}';
    for (const [a, expected] of [[1, 'yes'], [0, 'no'], ['', 'no'], [[], 'no'], [[0], 'yes'], [{}, 'yes'], [undefined, 'no']]) assert.equal(render(t, { a }), expected);
    assert.equal(render('a{{#if x}}b{{/if}}c', {}), 'ac');
});
test('each', () => {
    assert.equal(render('{{#each l}}{{@index}}:{{this}};{{/each}}', { l: ['a', '<'] }), '0:a;1:&lt;;');
    assert.equal(render('{{#each l}}{{name}}{{sign}}{{/each}}', { sign: '!', name: 'out', l: [{ name: 'a' }, { x: 1 }] }), 'a!out!');
    assert.equal(render('{{#each l}}x{{else}}none{{/each}}{{#each m}}x{{else}}none{{/each}}', { l: [] }), 'nonenone');
});
test('nested', () => {
    const t = '{{#each rows}}{{#if cells}}{{#each cells}}{{this}}{{@index}} {{/each}}{{else}}-{{/if}}|{{/each}}';
    assert.equal(render(t, { rows: [{ cells: ['a', 'b'] }, { cells: [] }] }), 'a0 b1 |-|');
    assert.equal(render('{{#if a}}{{#if b}}1{{else}}2{{/if}}{{else}}3{{/if}}', { a: 1 }), '2');
});
test('wrong blocks', () => {
    for (const t of ['{{#if a}}', '{{/if}}', '{{else}}', '{{#if a}}{{/each}}', '{{#each a}}{{#if b}}{{/each}}{{/if}}']) assert.throws(() => render(t, { a: [1] }), Error, t);
});
test('data is not a template', () => {
    assert.equal(render('{{a}}{{{a}}}', { a: '{{b}}', b: 'no' }), '{{b}}{{b}}');
    assert.equal(render('{{#each l}}{{this}}{{/each}}', { l: ['{{/each}}'] }), '{{/each}}');
});
