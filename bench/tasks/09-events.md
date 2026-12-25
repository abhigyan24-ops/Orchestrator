title: Fix an event emitter
level: medium
language: javascript

`Emitter` in `lib/emitter.js` has faults:

1. When a listener removes itself while an event is being sent, the next listener is skipped.
2. `once` listeners cannot be removed with `off(name, listener)`.
3. When one listener throws, the others are not called. All of them have to be called, and afterwards the first error is thrown.
4. An event with the name `constructor` crashes.

A listener that is added during an event is first called for the next event. A listener that is removed during an event, before its turn, is not called any more. The same function may be added twice and is then called twice, and `off` removes one of them, the one added last. `emit` returns true when there was at least one listener. Keep the names of the methods.
=== start: lib/emitter.js
'use strict';

class Emitter {
    constructor() {
        this.listeners = {};
    }

    on(name, listener) {
        (this.listeners[name] = this.listeners[name] || []).push(listener);
        return this;
    }

    once(name, listener) {
        const wrapper = (...args) => {
            this.off(name, wrapper);
            listener(...args);
        };
        return this.on(name, wrapper);
    }

    off(name, listener) {
        const list = this.listeners[name] || [];
        const index = list.indexOf(listener);
        if (index >= 0) list.splice(index, 1);
        return this;
    }

    emit(name, ...args) {
        const list = this.listeners[name] || [];
        list.forEach(listener => listener(...args));
        return list.length > 0;
    }
}

module.exports = { Emitter };
=== solution: lib/emitter.js
'use strict';

class Emitter {
    constructor() {
        this.listeners = new Map();
    }

    _add(name, listener, once) {
        if (!this.listeners.has(name)) this.listeners.set(name, []);
        this.listeners.get(name).push({ listener, once, active: true });
        return this;
    }

    on(name, listener) {
        return this._add(name, listener, false);
    }

    once(name, listener) {
        return this._add(name, listener, true);
    }

    _drop(name, entry) {
        const list = this.listeners.get(name) || [], index = list.indexOf(entry);
        if (index >= 0) list.splice(index, 1);
        entry.active = false;
    }

    off(name, listener) {
        const entry = (this.listeners.get(name) || []).findLast(e => e.listener === listener);
        if (entry) this._drop(name, entry);
        return this;
    }

    emit(name, ...args) {
        const list = [...(this.listeners.get(name) || [])], errors = [];
        for (const entry of list) {
            if (!entry.active) continue;
            if (entry.once) this._drop(name, entry);
            try { entry.listener(...args); } catch (error) { errors.push(error); }
        }
        if (errors.length) throw errors[0];
        return list.length > 0;
    }
}

module.exports = { Emitter };
=== hidden: emitter.test.js
const test = require('node:test');
const assert = require('node:assert');
const { Emitter } = require('../lib/emitter.js');

function setup() {
    const log = [];
    return { e: new Emitter(), log, say: word => () => { log.push(word); } };
}

test('arguments and result', () => {
    const { e, log } = setup();
    assert.equal(e.emit('x'), false);
    e.on('x', (a, b) => log.push(a + b));
    assert.equal(e.emit('x', 1, 2), true);
    assert.deepEqual(log, [3]);
});
test('removing itself', () => {
    const { e, log, say } = setup();
    const first = () => { log.push('first'); e.off('x', first); };
    e.on('x', first).on('x', say('second'));
    e.emit('x'); e.emit('x');
    assert.deepEqual(log, ['first', 'second', 'second']);
});
test('once', () => {
    const { e, log, say } = setup();
    e.once('x', say('once')).on('x', say('always'));
    e.emit('x'); e.emit('x');
    assert.deepEqual(log, ['once', 'always', 'always']);
    assert.equal(new Emitter().once('y', () => {}).emit('y'), true);
});
test('once can be removed', () => {
    const { e, log, say } = setup(), f = say('f');
    e.once('x', f).off('x', f);
    assert.equal(e.emit('x'), false);
    assert.deepEqual(log, []);
});
test('once is gone before its call', () => {
    const { e, log } = setup();
    e.once('x', () => { log.push(1); if (log.length < 5) e.emit('x'); });
    e.emit('x');
    assert.deepEqual(log, [1]);
});
test('errors', () => {
    const { e, log, say } = setup();
    e.on('x', () => { throw new Error('one'); }).on('x', () => { throw new Error('two'); }).on('x', say('last'));
    assert.throws(() => e.emit('x'), /one/);
    assert.deepEqual(log, ['last']);
});
test('special names', () => {
    const { e, log, say } = setup();
    for (const name of ['constructor', '__proto__', 'toString']) {
        assert.equal(e.emit(name), false);
        e.on(name, say(name));
        assert.equal(e.emit(name), true);
    }
    assert.equal(log.length, 3);
});
test('added during an event', () => {
    const { e, log, say } = setup();
    e.once('x', () => { e.on('x', say('new')); });
    e.emit('x');
    assert.deepEqual(log, []);
    e.emit('x');
    assert.deepEqual(log, ['new']);
});
test('removed before its turn', () => {
    const { e, log, say } = setup(), late = say('late');
    e.on('x', () => e.off('x', late)).on('x', late);
    e.emit('x');
    assert.deepEqual(log, []);
});
test('the same function twice', () => {
    const { e, log, say } = setup(), f = say('f');
    e.on('x', f).on('x', say('between')).on('x', f).off('x', f);
    e.emit('x');
    assert.deepEqual(log, ['f', 'between']);
});
