import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const ResumeCache = require('../static/resume_cache.js');

function createMockIndexedDB({ failOpen = false, failGet = false, failPut = false } = {}) {
    const stores = new Map();

    function makeRequest(executor) {
        const req = {
            result: undefined,
            error: null,
            onsuccess: null,
            onerror: null,
            onupgradeneeded: null,
            onblocked: null,
            transaction: null,
        };
        queueMicrotask(() => executor(req));
        return req;
    }

    function ensureStore(dbName, storeName) {
        if (!stores.has(dbName)) stores.set(dbName, new Map());
        const dbStores = stores.get(dbName);
        if (!dbStores.has(storeName)) dbStores.set(storeName, new Map());
        return dbStores.get(storeName);
    }

    return {
        _stores: stores,
        open(dbName) {
            return makeRequest((req) => {
                if (failOpen) {
                    req.error = new Error('IDB open failed');
                    if (typeof req.onerror === 'function') req.onerror({ target: req });
                    return;
                }
                const storeNames = new Set(stores.has(dbName) ? stores.get(dbName).keys() : []);
                const db = {
                    objectStoreNames: {
                        contains: (name) => storeNames.has(name),
                    },
                    createObjectStore(name) {
                        storeNames.add(name);
                        ensureStore(dbName, name);
                        return {
                            indexNames: { contains: () => false },
                            createIndex() {},
                        };
                    },
                    transaction(storeName) {
                        const map = ensureStore(dbName, storeName);
                        const tx = {
                            oncomplete: null,
                            onerror: null,
                            onabort: null,
                            objectStore() {
                                return {
                                    indexNames: { contains: () => false },
                                    get(key) {
                                        return makeRequest((getReq) => {
                                            if (failGet) {
                                                getReq.error = new Error('IDB get failed');
                                                if (typeof getReq.onerror === 'function') getReq.onerror({ target: getReq });
                                                return;
                                            }
                                            getReq.result = map.get(key);
                                            if (typeof getReq.onsuccess === 'function') getReq.onsuccess({ target: getReq });
                                            queueMicrotask(() => {
                                                if (typeof tx.oncomplete === 'function') tx.oncomplete();
                                            });
                                        });
                                    },
                                    put(val) {
                                        return makeRequest((putReq) => {
                                            if (failPut) {
                                                putReq.error = new Error('IDB put failed');
                                                if (typeof tx.onerror === 'function') tx.onerror();
                                                return;
                                            }
                                            map.set(val.cacheKey, structuredClone(val));
                                            if (typeof putReq.onsuccess === 'function') putReq.onsuccess({ target: putReq });
                                            queueMicrotask(() => {
                                                if (typeof tx.oncomplete === 'function') tx.oncomplete();
                                            });
                                        });
                                    },
                                    delete(key) {
                                        return makeRequest((delReq) => {
                                            map.delete(key);
                                            if (typeof delReq.onsuccess === 'function') delReq.onsuccess({ target: delReq });
                                            queueMicrotask(() => {
                                                if (typeof tx.oncomplete === 'function') tx.oncomplete();
                                            });
                                        });
                                    },
                                    openCursor() {
                                        return makeRequest((curReq) => {
                                            const entries = Array.from(map.entries());
                                            let idx = 0;
                                            function step() {
                                                if (idx >= entries.length) {
                                                    curReq.result = null;
                                                    if (typeof curReq.onsuccess === 'function') curReq.onsuccess({ target: curReq });
                                                    queueMicrotask(() => {
                                                        if (typeof tx.oncomplete === 'function') tx.oncomplete();
                                                    });
                                                    return;
                                                }
                                                const [k, v] = entries[idx++];
                                                curReq.result = {
                                                    value: v,
                                                    delete() { map.delete(k); },
                                                    continue() { queueMicrotask(step); },
                                                };
                                                if (typeof curReq.onsuccess === 'function') curReq.onsuccess({ target: curReq });
                                            }
                                            step();
                                        });
                                    },
                                };
                            },
                        };
                        return tx;
                    },
                    close() {},
                };
                if (typeof req.onupgradeneeded === 'function') {
                    req.onupgradeneeded({ target: { result: db } });
                }
                req.result = db;
                if (typeof req.onsuccess === 'function') req.onsuccess({ target: req });
            });
        },
    };
}

function makeFile(name, content) {
    const buf = new TextEncoder().encode(content).buffer;
    return {
        name,
        size: buf.byteLength,
        async arrayBuffer() {
            return buf.slice(0);
        },
    };
}

function makeValidResponse(overrides = {}) {
    return {
        status: 'valid',
        question_generation_source: 'groq',
        candidate_category: 'Fresher',
        graduation_year: 2027,
        target_role: overrides.target_role ?? null,
        skills: {
            programming_languages: ['Python'],
            frameworks: ['FastAPI'],
            tools_and_libraries: ['Git'],
            concepts: ['REST APIs'],
        },
        experience: [],
        projects: [
            {
                name: 'ReviewLens AI',
                technologies: ['Python', 'FastAPI'],
                contributions: ['Built review analysis API.'],
                metrics: [],
            },
        ],
        achievements: [],
        interview_context: {
            experience_level: 'Entry Level',
            primary_domains: ['Backend'],
            strongest_skills: ['Python', 'FastAPI'],
            interview_focus: ['Python', 'FastAPI'],
        },
        interview_questions: [
            { slot: 1, category: 'Warm-up', question: 'Could you briefly introduce yourself and walk me through your professional background?' },
            { slot: 2, category: 'Core Competence', question: 'How do you structure REST APIs in FastAPI?' },
            { slot: 3, category: 'Applied Proof', question: 'What did you build in ReviewLens AI?' },
            { slot: 4, category: 'Critical Thinking / Problem Solving', question: 'How would you debug a slow endpoint?' },
            { slot: 5, category: 'Role Fit & Bar-Raiser', question: 'How do you handle feedback?' },
        ],
        ...overrides,
    };
}

function createAppHarness({ mockIDB, mockCrypto = globalThis.crypto, fetchHandler, initialUserId = null }) {
    const elements = new Map();
    const makeEl = (id) => {
        if (elements.has(id)) return elements.get(id);
        const listeners = {};
        const children = [];
        const el = {
            id,
            hidden: false,
            disabled: false,
            textContent: '',
            innerHTML: '',
            value: '',
            files: [],
            style: {},
            children,
            className: '',
            classList: {
                _set: new Set(['open']),
                add(c) { this._set.add(c); },
                remove(c) { this._set.delete(c); },
                toggle(c, f) { if (f === undefined) { this._set.has(c) ? this._set.delete(c) : this._set.add(c); } else if (f) this._set.add(c); else this._set.delete(c); },
                contains(c) { return this._set.has(c); },
            },
            setAttribute() {},
            getAttribute() { return null; },
            appendChild(child) { children.push(child); },
            focus() {},
            querySelector() { return null; },
            getBoundingClientRect() { return { height: 80, top: 0 }; },
            getContext() { return null; },
            addEventListener(type, fn) {
                listeners[type] = listeners[type] || [];
                listeners[type].push(fn);
            },
            async dispatch(type, evt = {}) {
                for (const fn of listeners[type] || []) {
                    await fn(evt);
                }
            },
        };
        elements.set(id, el);
        return el;
    };

    const windowListeners = {};
    const utterances = [];
    const storageMap = new Map();
    if (initialUserId) storageMap.set('career_bot_user_id', initialUserId);

    const context = {
        console,
        setTimeout,
        clearTimeout,
        setInterval,
        clearInterval,
        requestAnimationFrame() { return 0; },
        CustomEvent: class { constructor(type, detail) { this.type = type; this.detail = detail; } },
        FormData: class { append() {} },
        localStorage: {
            getItem: (k) => (storageMap.has(k) ? storageMap.get(k) : null),
            setItem: (k, v) => storageMap.set(k, String(v)),
            removeItem: (k) => storageMap.delete(k),
        },
        sessionStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
        fetch: fetchHandler,
        indexedDB: mockIDB,
        crypto: mockCrypto,
        speechSynthesis: {
            getVoices: () => [{ name: 'English US', lang: 'en-US', default: true }],
            speak(u) { utterances.push(u); },
            cancel() {},
        },
        SpeechSynthesisUtterance: class { constructor(text) { this.text = text; this.lang = ''; } },
        location: { pathname: '/mock-interview', hash: '', search: '', hostname: 'localhost' },
        history: {},
        document: {
            body: { style: {}, classList: { add() {}, remove() {} }, prepend() {} },
            getElementById: (id) => makeEl(id),
            querySelector: () => null,
            querySelectorAll: () => [],
            createElement: (tag) => makeEl(`anon_${tag}_${Math.random()}`),
            addEventListener() {},
            removeEventListener() {},
        },
        window: null,
    };
    context.window = context;
    context.addEventListener = (type, fn) => {
        windowListeners[type] = windowListeners[type] || [];
        windowListeners[type].push(fn);
    };
    context.dispatchEvent = (evt) => {
        for (const fn of windowListeners[evt.type] || []) fn(evt);
    };

    const cacheCode = fs.readFileSync(new URL('../static/resume_cache.js', import.meta.url), 'utf8');
    const ttsCode = fs.readFileSync(new URL('../static/interview_tts.js', import.meta.url), 'utf8');
    const appCode = fs.readFileSync(new URL('../static/app.js', import.meta.url), 'utf8');
    vm.runInNewContext(cacheCode, context);
    vm.runInNewContext(ttsCode, context);
    vm.runInNewContext(appCode, context);

    return {
        context,
        makeEl,
        utterances,
        async init() {
            for (const fn of windowListeners.DOMContentLoaded || []) {
                await fn();
            }
        },
    };
}

test('1-4: cache miss calls backend, identical file hits cache, different role or content misses cache', async () => {
    const mockIDB = createMockIndexedDB();
    let fetchCount = 0;
    const responseFor = (role) => makeValidResponse({ target_role: role || null });

    // Session 1: first upload -> cache miss
    const h1 = createAppHarness({
        mockIDB,
        initialUserId: 'user-1',
        fetchHandler: async (url) => {
            if (url === '/interview/upload-resume') {
                fetchCount += 1;
                return { ok: true, status: 200, async json() { return responseFor('Backend Engineer'); } };
            }
            return { ok: true, status: 200, async json() { return {}; } };
        },
    });
    await h1.init();
    h1.makeEl('resume_file_input').files = [makeFile('cv.pdf', 'RESUME CONTENT A')];
    await h1.makeEl('resume_file_input').dispatch('change');
    h1.makeEl('target_role_input').value = 'Backend Engineer';
    await h1.makeEl('start_mock_interview_btn').dispatch('click');
    assert.equal(fetchCount, 1);

    // Session 2 (new page load, new File instance with identical bytes & same role) -> cache hit
    const h2 = createAppHarness({
        mockIDB,
        initialUserId: 'user-1',
        fetchHandler: async (url) => {
            if (url === '/interview/upload-resume') {
                fetchCount += 1;
                return { ok: true, status: 200, async json() { return responseFor('Backend Engineer'); } };
            }
            return { ok: true, status: 200, async json() { return {}; } };
        },
    });
    await h2.init();
    h2.makeEl('resume_file_input').files = [makeFile('cv_copy.pdf', 'RESUME CONTENT A')];
    await h2.makeEl('resume_file_input').dispatch('change');
    h2.makeEl('target_role_input').value = 'Backend Engineer';
    await h2.makeEl('start_mock_interview_btn').dispatch('click');
    assert.equal(fetchCount, 1);
    assert.equal(h2.makeEl('resume_status').textContent, 'Resume analyzed successfully.');
    assert.equal(h2.utterances.length, 1);
    assert.match(h2.utterances[0].text, /Could you briefly introduce yourself/);

    // Different target role with identical file -> cache miss
    h2.makeEl('target_role_input').value = 'ML Engineer';
    await h2.makeEl('start_mock_interview_btn').dispatch('click');
    assert.equal(fetchCount, 2);

    // Different resume content -> cache miss
    h2.makeEl('resume_file_input').files = [makeFile('cv2.pdf', 'RESUME CONTENT B')];
    await h2.makeEl('resume_file_input').dispatch('change');
    h2.makeEl('target_role_input').value = 'Backend Engineer';
    await h2.makeEl('start_mock_interview_btn').dispatch('click');
    assert.equal(fetchCount, 3);
});

test('5-6: user scopes are isolated and sign-out clears cached entries for that user', async () => {
    const mockIDB = createMockIndexedDB();
    const cache = ResumeCache.createResumeCache({ indexedDB: mockIDB });
    const file = makeFile('cv.pdf', 'SAME BYTES');
    const fileHash = await cache.hashFile(file);

    await cache.setCachedExtraction({
        userId: 'user-A',
        fileHash,
        targetRole: 'Backend Engineer',
        response: makeValidResponse({ target_role: 'Backend Engineer' }),
    });

    // User B and anonymous scope cannot read User A's entry
    assert.equal(await cache.getCachedExtraction({ userId: 'user-B', fileHash, targetRole: 'Backend Engineer' }), null);
    assert.equal(await cache.getCachedExtraction({ userId: null, fileHash, targetRole: 'Backend Engineer' }), null);
    assert.notEqual(await cache.getCachedExtraction({ userId: 'user-A', fileHash, targetRole: 'Backend Engineer' }), null);

    // Sign-out in app.js clears User A's cache without clearing User B's
    await cache.setCachedExtraction({
        userId: 'user-B',
        fileHash,
        targetRole: 'Backend Engineer',
        response: makeValidResponse({ target_role: 'Backend Engineer' }),
    });
    const h = createAppHarness({
        mockIDB,
        initialUserId: 'user-A',
        fetchHandler: async () => ({ ok: true, status: 200, async json() { return {}; } }),
    });
    await h.init();
    h.context.signOutUser();
    // Wait for async clearUserCache microtasks
    await new Promise((r) => setTimeout(r, 20));

    assert.equal(await cache.getCachedExtraction({ userId: 'user-A', fileHash, targetRole: 'Backend Engineer' }), null);
    assert.notEqual(await cache.getCachedExtraction({ userId: 'user-B', fileHash, targetRole: 'Backend Engineer' }), null);
});

test('7: invalid, fallback (including 5-question fallback), missing-metadata, and partial responses are not cached', async () => {
    const mockIDB = createMockIndexedDB();
    const cache = ResumeCache.createResumeCache({ indexedDB: mockIDB });
    const fileHash = await cache.hashFile(makeFile('cv.pdf', 'DATA'));

    const validGroq = makeValidResponse();
    const fallbackFiveQuestions = makeValidResponse({ question_generation_source: 'fallback' });
    const missingSource = makeValidResponse();
    delete missingSource.question_generation_source;
    const partialFourQuestions = makeValidResponse({
        interview_questions: validGroq.interview_questions.slice(0, 4),
    });
    const invalidStatus = makeValidResponse({ status: 'invalid' });

    assert.equal(await cache.setCachedExtraction({ userId: 'u1', fileHash, targetRole: '', response: fallbackFiveQuestions }), false);
    assert.equal(await cache.setCachedExtraction({ userId: 'u1', fileHash, targetRole: '', response: missingSource }), false);
    assert.equal(await cache.setCachedExtraction({ userId: 'u1', fileHash, targetRole: '', response: partialFourQuestions }), false);
    assert.equal(await cache.setCachedExtraction({ userId: 'u1', fileHash, targetRole: '', response: invalidStatus }), false);
    assert.equal(await cache.getCachedExtraction({ userId: 'u1', fileHash, targetRole: '' }), null);

    // Valid 5-question Groq response is cached
    assert.equal(await cache.setCachedExtraction({ userId: 'u1', fileHash, targetRole: '', response: validGroq }), true);
    assert.deepEqual(await cache.getCachedExtraction({ userId: 'u1', fileHash, targetRole: '' }), validGroq);
});

test('8-9: IndexedDB unavailable/failing and SHA-256 failures do not break uploads', async () => {
    let fetchCount = 0;
    const h1 = createAppHarness({
        mockIDB: null,
        mockCrypto: null,
        fetchHandler: async (url) => {
            if (url === '/interview/upload-resume') {
                fetchCount += 1;
                return { ok: true, status: 200, async json() { return makeValidResponse(); } };
            }
            return { ok: true, status: 200, async json() { return {}; } };
        },
    });
    await h1.init();
    h1.makeEl('resume_file_input').files = [makeFile('cv.pdf', 'RESUME')];
    await h1.makeEl('resume_file_input').dispatch('change');
    await h1.makeEl('start_mock_interview_btn').dispatch('click');
    assert.equal(fetchCount, 1);
    assert.equal(h1.makeEl('resume_status').textContent, 'Resume analyzed successfully.');

    const failingIDB = createMockIndexedDB({ failOpen: true });
    const cache = ResumeCache.createResumeCache({
        indexedDB: failingIDB,
        crypto: { subtle: { async digest() { throw new Error('crypto fail'); } } },
    });
    assert.equal(await cache.hashFile(makeFile('cv.pdf', 'X')), null);
    assert.equal(await cache.getCachedExtraction({ userId: 'u', fileHash: 'abc', targetRole: '' }), null);
    assert.equal(await cache.setCachedExtraction({ userId: 'u', fileHash: 'abc', targetRole: '', response: makeValidResponse() }), false);
});

test('10: cached response renders all 5 questions and plays TTS sequentially', async () => {
    const mockIDB = createMockIndexedDB();
    const cache = ResumeCache.createResumeCache({ indexedDB: mockIDB });
    const file = makeFile('cv.pdf', 'TTS RESUME');
    const fileHash = await cache.hashFile(file);
    await cache.setCachedExtraction({
        userId: null,
        fileHash,
        targetRole: '',
        response: makeValidResponse(),
    });

    let fetchCount = 0;
    const h = createAppHarness({
        mockIDB,
        fetchHandler: async (url) => {
            if (url === '/interview/upload-resume') fetchCount += 1;
            return { ok: true, status: 200, async json() { return {}; } };
        },
    });
    await h.init();
    h.makeEl('resume_file_input').files = [file];
    await h.makeEl('resume_file_input').dispatch('change');
    await h.makeEl('start_mock_interview_btn').dispatch('click');

    assert.equal(fetchCount, 0);
    assert.equal(h.makeEl('resume_interview_questions_list').children.length, 5);
    assert.equal(h.utterances.length, 1);
    for (let i = 1; i < 5; i += 1) {
        h.utterances[i - 1].onend();
    }
    assert.equal(h.utterances.length, 5);
    assert.equal(h.utterances[4].text, 'How do you handle feedback?');
});

test('11: expired, corrupted, or outdated cache entries are safely ignored and purged', async () => {
    const mockIDB = createMockIndexedDB();
    let nowTs = 1000;
    const cache = ResumeCache.createResumeCache({
        indexedDB: mockIDB,
        ttlMs: 5000,
        now: () => nowTs,
    });
    const fileHash = await cache.hashFile(makeFile('cv.pdf', 'EXPIRY'));
    await cache.setCachedExtraction({
        userId: 'u1',
        fileHash,
        targetRole: '',
        response: makeValidResponse(),
    });
    assert.notEqual(await cache.getCachedExtraction({ userId: 'u1', fileHash, targetRole: '' }), null);

    // Expired
    nowTs = 7000;
    assert.equal(await cache.getCachedExtraction({ userId: 'u1', fileHash, targetRole: '' }), null);

    // Outdated cacheVersion (v1 from before question_generation_source) or corrupted payload
    const key = ResumeCache.buildCacheKey({ userId: 'u1', fileHash, targetRole: '' });
    const storeMap = mockIDB._stores.get(ResumeCache.DB_NAME).get(ResumeCache.STORE_NAME);
    storeMap.set(key, {
        cacheKey: key,
        userScope: 'user:u1',
        cacheVersion: 1,
        expiresAt: nowTs + 10000,
        response: makeValidResponse(),
    });
    assert.equal(await cache.getCachedExtraction({ userId: 'u1', fileHash, targetRole: '' }), null);
    assert.equal(storeMap.has(key), false);

    storeMap.set(key, { cacheKey: key, userScope: 'user:u1', cacheVersion: ResumeCache.CACHE_SCHEMA_VERSION, expiresAt: nowTs + 10000, response: 'corrupted' });
    assert.equal(await cache.getCachedExtraction({ userId: 'u1', fileHash, targetRole: '' }), null);
    assert.equal(storeMap.has(key), false);
});
