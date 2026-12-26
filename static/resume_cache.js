(function (root, factory) {
    const api = factory();
    if (typeof module !== 'undefined' && module.exports) {
        module.exports = api;
    }
    if (root) {
        root.ResumeCache = api;
    }
})(typeof window !== 'undefined' ? window : globalThis, function () {
    const DB_NAME = 'hirekrkedekho_resume_cache';
    const STORE_NAME = 'resume_extractions';
    const DB_VERSION = 1;
    const CACHE_SCHEMA_VERSION = 2;
    const DEFAULT_TTL_MS = 7 * 24 * 60 * 60 * 1000;

    function normalizeTargetRole(targetRole) {
        if (typeof targetRole !== 'string') return '';
        return targetRole
            .replace(/[\x00-\x1f\x7f]+/g, ' ')
            .trim()
            .replace(/\s+/g, ' ')
            .slice(0, 120)
            .trim()
            .toLowerCase();
    }

    function normalizeUserScope(userId) {
        if (typeof userId === 'string' && userId.trim()) {
            return 'user:' + userId.trim();
        }
        return 'anon';
    }

    function buildCacheKey(params) {
        const opts = params || {};
        const userScope = normalizeUserScope(opts.userId);
        const fileHash = typeof opts.fileHash === 'string' ? opts.fileHash.trim().toLowerCase() : '';
        const roleKey = normalizeTargetRole(opts.targetRole);
        return `${userScope}::${fileHash}::${roleKey}`;
    }

    function isCacheableResponse(data) {
        if (!data || typeof data !== 'object' || Array.isArray(data)) return false;
        if (typeof data.status !== 'string') return false;
        const statusVal = data.status.trim().toLowerCase();
        if (statusVal !== 'valid' && statusVal !== 'needs_review') return false;
        if (data.question_generation_source !== 'groq') return false;
        if (!Array.isArray(data.interview_questions) || data.interview_questions.length !== 5) {
            return false;
        }
        for (let i = 0; i < 5; i += 1) {
            const q = data.interview_questions[i];
            if (!q || typeof q !== 'object') return false;
            if (q.slot !== i + 1) return false;
            if (typeof q.question !== 'string' || !q.question.trim()) return false;
        }
        return true;
    }

    function createResumeCache(options) {
        const opts = options || {};
        const ttlMs = typeof opts.ttlMs === 'number' && opts.ttlMs > 0 ? opts.ttlMs : DEFAULT_TTL_MS;
        const getNow = typeof opts.now === 'function' ? opts.now : () => Date.now();

        function getIndexedDB() {
            if (opts.indexedDB !== undefined) return opts.indexedDB;
            return typeof indexedDB !== 'undefined' ? indexedDB : null;
        }

        function getCrypto() {
            if (opts.crypto !== undefined) return opts.crypto;
            return typeof crypto !== 'undefined' ? crypto : null;
        }

        async function hashFile(file) {
            try {
                if (!file) return null;
                const cryptoObj = getCrypto();
                if (!cryptoObj || !cryptoObj.subtle || typeof cryptoObj.subtle.digest !== 'function') {
                    return null;
                }
                let buffer;
                if (typeof file.arrayBuffer === 'function') {
                    buffer = await file.arrayBuffer();
                } else if (typeof Response !== 'undefined') {
                    buffer = await new Response(file).arrayBuffer();
                } else {
                    return null;
                }
                const hashBuffer = await cryptoObj.subtle.digest('SHA-256', buffer);
                const bytes = new Uint8Array(hashBuffer);
                let hex = '';
                for (let i = 0; i < bytes.length; i += 1) {
                    hex += bytes[i].toString(16).padStart(2, '0');
                }
                return hex || null;
            } catch (_) {
                return null;
            }
        }

        function openDb() {
            return new Promise((resolve) => {
                const idb = getIndexedDB();
                if (!idb || typeof idb.open !== 'function') {
                    resolve(null);
                    return;
                }
                let request;
                try {
                    request = idb.open(DB_NAME, DB_VERSION);
                } catch (_) {
                    resolve(null);
                    return;
                }
                if (!request) {
                    resolve(null);
                    return;
                }
                request.onupgradeneeded = function (event) {
                    try {
                        const db = event && event.target ? event.target.result : request.result;
                        if (!db) return;
                        let store;
                        if (!db.objectStoreNames || !db.objectStoreNames.contains(STORE_NAME)) {
                            store = db.createObjectStore(STORE_NAME, { keyPath: 'cacheKey' });
                        } else if (request.transaction) {
                            store = request.transaction.objectStore(STORE_NAME);
                        }
                        if (store && store.indexNames && !store.indexNames.contains('by_userScope')) {
                            store.createIndex('by_userScope', 'userScope', { unique: false });
                        }
                    } catch (_) {}
                };
                request.onsuccess = function (event) {
                    const db = (event && event.target ? event.target.result : request.result) || null;
                    resolve(db);
                };
                request.onerror = function () {
                    resolve(null);
                };
                request.onblocked = function () {
                    resolve(null);
                };
            });
        }

        function safeClose(db) {
            try {
                if (db && typeof db.close === 'function') db.close();
            } catch (_) {}
        }

        function deleteByKey(db, cacheKey) {
            return new Promise((resolve) => {
                try {
                    const tx = db.transaction(STORE_NAME, 'readwrite');
                    const store = tx.objectStore(STORE_NAME);
                    store.delete(cacheKey);
                    tx.oncomplete = () => resolve(true);
                    tx.onerror = () => resolve(false);
                    tx.onabort = () => resolve(false);
                } catch (_) {
                    resolve(false);
                }
            });
        }

        async function getCachedExtraction(params) {
            const input = params || {};
            const fileHash = typeof input.fileHash === 'string' ? input.fileHash.trim().toLowerCase() : '';
            if (!fileHash) return null;

            const db = await openDb();
            if (!db) return null;

            const userScope = normalizeUserScope(input.userId);
            const cacheKey = buildCacheKey({
                userId: input.userId,
                fileHash,
                targetRole: input.targetRole,
            });

            try {
                const record = await new Promise((resolve) => {
                    try {
                        const tx = db.transaction(STORE_NAME, 'readonly');
                        const store = tx.objectStore(STORE_NAME);
                        const req = store.get(cacheKey);
                        req.onsuccess = (event) => {
                            resolve((event && event.target ? event.target.result : req.result) || null);
                        };
                        req.onerror = () => resolve(null);
                        tx.onabort = () => resolve(null);
                    } catch (_) {
                        resolve(null);
                    }
                });

                if (!record || typeof record !== 'object') {
                    return null;
                }

                const nowTs = getNow();
                const isValidRecord =
                    record.cacheVersion === CACHE_SCHEMA_VERSION &&
                    record.userScope === userScope &&
                    typeof record.expiresAt === 'number' &&
                    record.expiresAt > nowTs &&
                    isCacheableResponse(record.response);

                if (!isValidRecord) {
                    await deleteByKey(db, cacheKey);
                    return null;
                }

                return record.response;
            } catch (_) {
                return null;
            } finally {
                safeClose(db);
            }
        }

        async function setCachedExtraction(params) {
            const input = params || {};
            const fileHash = typeof input.fileHash === 'string' ? input.fileHash.trim().toLowerCase() : '';
            if (!fileHash || !isCacheableResponse(input.response)) {
                return false;
            }

            const db = await openDb();
            if (!db) return false;

            const userScope = normalizeUserScope(input.userId);
            const cacheKey = buildCacheKey({
                userId: input.userId,
                fileHash,
                targetRole: input.targetRole,
            });
            const nowTs = getNow();
            const entry = {
                cacheKey,
                userScope,
                fileHash,
                targetRole: normalizeTargetRole(input.targetRole),
                cacheVersion: CACHE_SCHEMA_VERSION,
                cachedAt: nowTs,
                expiresAt: nowTs + ttlMs,
                response: input.response,
            };

            try {
                return await new Promise((resolve) => {
                    try {
                        const tx = db.transaction(STORE_NAME, 'readwrite');
                        const store = tx.objectStore(STORE_NAME);
                        store.put(entry);
                        tx.oncomplete = () => resolve(true);
                        tx.onerror = () => resolve(false);
                        tx.onabort = () => resolve(false);
                    } catch (_) {
                        resolve(false);
                    }
                });
            } catch (_) {
                return false;
            } finally {
                safeClose(db);
            }
        }

        async function clearUserCache(userId) {
            const db = await openDb();
            if (!db) return false;

            const userScope = normalizeUserScope(userId);
            try {
                return await new Promise((resolve) => {
                    try {
                        const tx = db.transaction(STORE_NAME, 'readwrite');
                        const store = tx.objectStore(STORE_NAME);
                        const cursorReq =
                            store.indexNames && store.indexNames.contains('by_userScope') && typeof IDBKeyRange !== 'undefined'
                                ? store.index('by_userScope').openCursor(IDBKeyRange.only(userScope))
                                : store.openCursor();

                        cursorReq.onsuccess = function (event) {
                            const cursor = event && event.target ? event.target.result : cursorReq.result;
                            if (!cursor) return;
                            const val = cursor.value;
                            if (!val || val.userScope === userScope) {
                                cursor.delete();
                            }
                            cursor.continue();
                        };
                        cursorReq.onerror = () => resolve(false);
                        tx.oncomplete = () => resolve(true);
                        tx.onerror = () => resolve(false);
                        tx.onabort = () => resolve(false);
                    } catch (_) {
                        resolve(false);
                    }
                });
            } catch (_) {
                return false;
            } finally {
                safeClose(db);
            }
        }

        return {
            DB_NAME,
            STORE_NAME,
            DB_VERSION,
            CACHE_SCHEMA_VERSION,
            normalizeTargetRole,
            normalizeUserScope,
            buildCacheKey,
            isCacheableResponse,
            hashFile,
            getCachedExtraction,
            setCachedExtraction,
            clearUserCache,
        };
    }

    const defaultCache = createResumeCache();

    return {
        DB_NAME,
        STORE_NAME,
        DB_VERSION,
        CACHE_SCHEMA_VERSION,
        createResumeCache,
        normalizeTargetRole,
        normalizeUserScope,
        buildCacheKey,
        isCacheableResponse,
        hashFile: defaultCache.hashFile,
        getCachedExtraction: defaultCache.getCachedExtraction,
        setCachedExtraction: defaultCache.setCachedExtraction,
        clearUserCache: defaultCache.clearUserCache,
    };
});
