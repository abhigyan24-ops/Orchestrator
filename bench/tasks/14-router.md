title: Build a small web router
level: hard
language: javascript

`lib/router.js` finds a handler only for an exact path. Extend it, and put the comparison of a pattern with a path into `lib/match.js`, which exports `match(pattern, path)`. `match` returns an object with the parameters, or `null`.

Patterns:
- `/users/:id` takes one part of the path. The value is decoded with `decodeURIComponent`. When that fails, the pattern does not match.
- `/files/*` takes one or more parts at the end. The parameter `rest` holds them, each decoded, joined with `/`.
- A `/` at the end of the path or the pattern makes no difference, except that `/` itself stays `/`. Empty parts in the middle, as in `/users//5`, match nothing.
- The object with the parameters must not contain anything that is not in the path, so `match('/a', '/a').constructor` is `undefined`.

`Router`:
- `use(fn)` adds a middleware `fn(request, next)`. They run in the order they were added, around the handler. Each returns, or resolves to, the response, and may change what `await next()` returned. A middleware that does not call `next` stops the request. A second call of `next` in the same middleware rejects with an `Error`.
- `add(method, pattern, handler)` stays. `handle(request)` is async and calls `handler(request)` with `request.params` set. The caller's object must not be changed.
- When several patterns match, the most exact one wins, no matter in which order they were added: compare part by part from the left, plain text before `:name` before `*`. With equal patterns the first one wins.
- The query (`?` and what follows) is not part of the path. `request.query` is an object with it, decoded, in which the last value of a repeated name counts.
- Without a matching path the response is `{ status: 404 }`. When the path exists only for other methods, it is `{ status: 405, allow: [...] }` with these methods sorted, each once. Middlewares also run for these two.
- `HEAD` uses the `GET` handler when there is no `HEAD` handler for that path, and `allow` contains `HEAD` whenever it contains `GET`.
=== start: lib/router.js
'use strict';

class Router {
    constructor() {
        this.routes = [];
    }

    add(method, pattern, handler) {
        this.routes.push({ method, pattern, handler });
        return this;
    }

    async handle(request) {
        const route = this.routes.find(r => r.method === request.method && r.pattern === request.path);
        return route ? route.handler(request) : { status: 404 };
    }
}

module.exports = { Router };
=== solution: lib/match.js
'use strict';

const parts = path => path.replace(/^\//, '').replace(/\/$/, '').split('/');

function match(pattern, path) {
    const want = parts(pattern), have = parts(path), params = Object.create(null);
    if (path !== '/' && have.some(part => part === '')) return null;
    try {
        for (const [i, part] of want.entries()) {
            if (part === '*') {
                if (i >= have.length || have[i] === '') return null;
                params.rest = have.slice(i).map(decodeURIComponent).join('/');
                return params;
            }
            if (i >= have.length) return null;
            if (part.startsWith(':')) {
                if (have[i] === '') return null;
                params[part.slice(1)] = decodeURIComponent(have[i]);
            } else if (part !== have[i]) return null;
        }
    } catch {
        return null;
    }
    return want.length === have.length ? params : null;
}

function compare(a, b) {
    const rank = part => part === '*' ? 2 : part.startsWith(':') ? 1 : 0;
    const x = parts(a).map(rank), y = parts(b).map(rank);
    for (let i = 0; i < Math.min(x.length, y.length); i++) if (x[i] !== y[i]) return x[i] - y[i];
    return 0;
}

module.exports = { match, compare };
=== solution: lib/router.js
'use strict';

const { match, compare } = require('./match.js');

class Router {
    constructor() {
        this.routes = [];
        this.middlewares = [];
    }

    use(fn) {
        this.middlewares.push(fn);
        return this;
    }

    add(method, pattern, handler) {
        this.routes.push({ method, pattern, handler });
        return this;
    }

    _find(method, path) {
        const found = this.routes.map(route => ({ route, params: match(route.pattern, path) })).filter(r => r.params)
            .sort((a, b) => compare(a.route.pattern, b.route.pattern));
        const hit = found.find(r => r.route.method === method) || (method === 'HEAD' && found.find(r => r.route.method === 'GET'));
        if (hit) return { params: hit.params, handler: hit.route.handler };
        if (!found.length) return { params: {}, handler: () => ({ status: 404 }) };
        const methods = new Set(found.map(r => r.route.method));
        if (methods.has('GET')) methods.add('HEAD');
        return { params: {}, handler: () => ({ status: 405, allow: [...methods].sort() }) };
    }

    async handle(original) {
        const cut = original.path.indexOf('?');
        const path = cut < 0 ? original.path : original.path.slice(0, cut);
        const query = Object.fromEntries(new URLSearchParams(cut < 0 ? '' : original.path.slice(cut)));
        const { params, handler } = this._find(original.method, path);
        const request = { ...original, path, query, params };
        const run = async i => {
            if (i === this.middlewares.length) return handler(request);
            let called = false;
            return this.middlewares[i](request, async () => {
                if (called) throw new Error('next() was called twice.');
                called = true;
                return run(i + 1);
            });
        };
        return run(0);
    }
}

module.exports = { Router };
=== hidden: router.test.js
const test = require('node:test');
const assert = require('node:assert');
const { Router } = require('../lib/router.js');
// The task does not say in which form it is exported, so both count.
const lib = require('../lib/match.js');
const match = lib.match || lib;

const plain = o => o && { ...o };
const say = word => request => ({ status: 200, word, params: plain(request.params), query: plain(request.query) });
const get = (router, path, method = 'GET') => router.handle({ method, path });

test('match: parameters', () => {
    assert.deepEqual(plain(match('/users/:id', '/users/5')), { id: '5' });
    assert.deepEqual(plain(match('/users/:id/posts/:post', '/users/5/posts/a%20b')), { id: '5', post: 'a b' });
    assert.equal(match('/users/:id', '/users'), null);
    assert.equal(match('/users/:id', '/users/5/6'), null);
    assert.equal(match('/users/:id', '/users/%E0%A4%A'), null);
    assert.deepEqual(plain(match('/a', '/a')), {});
});
test('match: rest', () => {
    assert.deepEqual(plain(match('/files/*', '/files/a/b%20c')), { rest: 'a/b c' });
    assert.equal(match('/files/*', '/files'), null);
    assert.equal(match('/files/*', '/files/'), null);
});
test('match: slashes', () => {
    assert.ok(match('/users/', '/users'));
    assert.ok(match('/users', '/users/'));
    assert.ok(match('/', '/'));
    assert.equal(match('/', '/users'), null);
    assert.equal(match('/users/:id', '/users//5'), null);
    assert.equal(match('/users/:id', '/users//'), null);
    assert.equal(match('/files/*', '/files/a//b'), null);
});
test('match: nothing extra', () => assert.equal(match('/a', '/a').constructor, undefined));
test('the most exact pattern wins', async () => {
    const router = new Router().add('GET', '/*', say('rest')).add('GET', '/users/:id', say('id')).add('GET', '/users/me', say('me')).add('GET', '/:any/me', say('any'));
    assert.equal((await get(router, '/users/me')).word, 'me');
    assert.equal((await get(router, '/users/7')).word, 'id');
    assert.equal((await get(router, '/x/me')).word, 'any');
    assert.equal((await get(router, '/x/y/z')).word, 'rest');
    const same = new Router().add('GET', '/a/:x', say('first')).add('GET', '/a/:y', say('second'));
    assert.equal((await get(same, '/a/1')).word, 'first');
});
test('query', async () => {
    const router = new Router().add('GET', '/s', say('s'));
    assert.deepEqual((await get(router, '/s?q=a%20b&x=1&x=2')).query, { q: 'a b', x: '2' });
    assert.deepEqual((await get(router, '/s')).query, {});
});
test('404 and 405', async () => {
    const router = new Router().add('POST', '/a/:id', say('p')).add('GET', '/a/:id', say('g')).add('POST', '/a/b', say('p2')).add('DELETE', '/d', say('d'));
    assert.deepEqual(plain(await get(router, '/nope')), { status: 404 });
    assert.deepEqual(plain(await get(router, '/a/b', 'PUT')), { status: 405, allow: ['GET', 'HEAD', 'POST'] });
    assert.deepEqual(plain(await get(router, '/d')), { status: 405, allow: ['DELETE'] });
});
test('HEAD', async () => {
    const router = new Router().add('GET', '/a', say('get')).add('GET', '/b', say('get')).add('HEAD', '/b', say('head'));
    assert.equal((await get(router, '/a', 'HEAD')).word, 'get');
    assert.equal((await get(router, '/b', 'HEAD')).word, 'head');
});
test('middlewares run around the handler', async () => {
    const log = [];
    const router = new Router()
        .use(async (request, next) => { log.push('a'); const response = await next(); log.push('A'); return { ...response, by: 'a' }; })
        .use((request, next) => { log.push('b'); return next(); })
        .add('GET', '/x/:id', request => { log.push(request.params.id); return { status: 200 }; });
    assert.deepEqual(plain(await get(router, '/x/7')), { status: 200, by: 'a' });
    assert.deepEqual(log, ['a', 'b', '7', 'A']);
    assert.deepEqual(plain(await get(router, '/none')), { status: 404, by: 'a' });
});
test('a middleware can stop the request', async () => {
    let called = false;
    const router = new Router().use(() => ({ status: 401 })).add('GET', '/', () => { called = true; });
    assert.deepEqual(plain(await get(router, '/')), { status: 401 });
    assert.equal(called, false);
});
test('next twice', async () => {
    let calls = 0;
    const router = new Router().use(async (request, next) => { await next(); return next(); }).add('GET', '/', () => { calls++; return { status: 200 }; });
    await assert.rejects(get(router, '/'), Error);
    assert.equal(calls, 1);
});
test("the caller's request stays the same", async () => {
    const request = Object.freeze({ method: 'GET', path: '/x/1?a=1', user: 'me' });
    const router = new Router().add('GET', '/x/:id', r => ({ status: 200, user: r.user, id: r.params.id }));
    assert.deepEqual(plain(await router.handle(request)), { status: 200, user: 'me', id: '1' });
});
