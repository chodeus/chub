/**
 * apiCore signal handling — a caller-supplied AbortSignal must reach fetch and
 * be able to cancel, without losing the request timeout.
 */
import { apiCore, describeError } from './core.js';

const jsonResponse = (data = { ok: true }) => ({
    ok: true,
    status: 200,
    headers: { get: () => 'application/json' },
    json: async () => data,
});

// fetch that never settles until the signal aborts, so a test can drive timing.
const abortableFetch = () =>
    vi.fn(
        (_url, opts) =>
            new Promise((_resolve, reject) => {
                const signal = opts.signal;
                const fail = () => {
                    const err = new Error('aborted');
                    err.name = 'AbortError';
                    reject(err);
                };
                if (signal.aborted) return fail();
                signal.addEventListener('abort', fail, { once: true });
            })
    );

describe('apiCore.combineSignals', () => {
    it('returns the timeout signal untouched when no caller signal is given', () => {
        const timeout = new AbortController().signal;
        expect(apiCore.combineSignals(timeout, undefined)).toBe(timeout);
    });

    it('aborts when the caller aborts', () => {
        const timeout = new AbortController();
        const caller = new AbortController();
        const combined = apiCore.combineSignals(timeout.signal, caller.signal);
        expect(combined.aborted).toBe(false);
        caller.abort();
        expect(combined.aborted).toBe(true);
    });

    it('aborts when the timeout fires', () => {
        const timeout = new AbortController();
        const caller = new AbortController();
        const combined = apiCore.combineSignals(timeout.signal, caller.signal);
        timeout.abort();
        expect(combined.aborted).toBe(true);
    });

    it('is already aborted when the caller signal arrives aborted', () => {
        const caller = new AbortController();
        caller.abort();
        const combined = apiCore.combineSignals(new AbortController().signal, caller.signal);
        expect(combined.aborted).toBe(true);
    });
});

describe('apiCore.combineSignals relay fallback (no AbortSignal.any)', () => {
    let saved;
    beforeEach(() => {
        // Node has AbortSignal.any, so the relay branch is otherwise never run.
        saved = AbortSignal.any;
        AbortSignal.any = undefined;
    });
    afterEach(() => {
        AbortSignal.any = saved;
        // Here, not in the test body: a failing assertion would skip it and leak
        // the stubbed fetch into the next test, which then fails for no reason.
        vi.unstubAllGlobals();
    });

    it('still aborts from either source', () => {
        const timeout = new AbortController();
        const caller = new AbortController();
        const combined = apiCore.combineSignals(timeout.signal, caller.signal);
        expect(combined.aborted).toBe(false);
        timeout.abort();
        expect(combined.aborted).toBe(true);
    });

    it('detaches from the surviving source, so a reused caller signal is not pinned', () => {
        const timeout = new AbortController();
        const caller = new AbortController();
        const remove = vi.spyOn(caller.signal, 'removeEventListener');

        apiCore.combineSignals(timeout.signal, caller.signal);
        timeout.abort(); // the OTHER source fires

        // The regression: `once` only clears the listener that fired, leaving one
        // attached to the long-lived caller signal for every request it made.
        expect(remove).toHaveBeenCalledWith('abort', expect.any(Function));
    });

    it('releases the listener after a SUCCESSFUL request, not just an aborted one', async () => {
        // The gap in the first fix: on success neither signal ever aborts, so the
        // detach never ran and the listener sat on the caller signal until the
        // 30s timeout fired.
        vi.stubGlobal(
            'fetch',
            vi.fn(async () => jsonResponse())
        );
        const caller = new AbortController();
        const remove = vi.spyOn(caller.signal, 'removeEventListener');

        await apiCore.makeRequest('/ok', { signal: caller.signal });

        expect(remove).toHaveBeenCalledWith('abort', expect.any(Function));
    });

    it('does not accumulate listeners across many SUCCESSFUL requests', async () => {
        vi.stubGlobal(
            'fetch',
            vi.fn(async () => jsonResponse())
        );
        const caller = new AbortController();
        const add = vi.spyOn(caller.signal, 'addEventListener');
        const remove = vi.spyOn(caller.signal, 'removeEventListener');

        for (let i = 0; i < 4; i++) {
            await apiCore.makeRequest(`/ok${i}`, { signal: caller.signal });
        }
        expect(add).toHaveBeenCalledTimes(4);
        expect(remove).toHaveBeenCalledTimes(4);
    });

    it('does not accumulate listeners on a caller signal reused across requests', () => {
        const caller = new AbortController();
        const add = vi.spyOn(caller.signal, 'addEventListener');
        const remove = vi.spyOn(caller.signal, 'removeEventListener');

        for (let i = 0; i < 5; i++) {
            const timeout = new AbortController();
            apiCore.combineSignals(timeout.signal, caller.signal);
            timeout.abort();
        }
        expect(add).toHaveBeenCalledTimes(5);
        expect(remove).toHaveBeenCalledTimes(5); // one detach per completed request
    });
});

describe('apiCore.get request sharing', () => {
    afterEach(() => {
        vi.unstubAllGlobals();
        apiCore.clearCache();
    });

    it('does not let one caller abort a request shared with another', async () => {
        // Both callers hit the same URL; an AbortSignal stringifies to {} so they
        // collapse onto one tracker key. A's abort must not reject B.
        let settle;
        const fetchMock = vi.fn(
            (_url, opts) =>
                new Promise((resolve, reject) => {
                    settle = () => resolve(jsonResponse({ v: 1 }));
                    opts.signal.addEventListener(
                        'abort',
                        () => {
                            const err = new Error('aborted');
                            err.name = 'AbortError';
                            reject(err);
                        },
                        { once: true }
                    );
                })
        );
        vi.stubGlobal('fetch', fetchMock);

        const a = new AbortController();
        const pendingA = apiCore.get('/shared', { useCache: false, signal: a.signal });
        const pendingB = apiCore.get('/shared', {
            useCache: false,
            signal: new AbortController().signal,
        });

        a.abort();
        await expect(pendingA).rejects.toMatchObject({ name: 'AbortError' });

        settle();
        await expect(pendingB).resolves.toEqual({ v: 1 });
        expect(fetchMock).toHaveBeenCalledTimes(2); // each got its own request
    });

    it('still de-duplicates concurrent GETs when no signal is passed', async () => {
        const fetchMock = vi.fn(async () => jsonResponse({ v: 2 }));
        vi.stubGlobal('fetch', fetchMock);
        const [x, y] = await Promise.all([
            apiCore.get('/dedupe', { useCache: false }),
            apiCore.get('/dedupe', { useCache: false }),
        ]);
        expect(x).toEqual({ v: 2 });
        expect(y).toEqual({ v: 2 });
        expect(fetchMock).toHaveBeenCalledTimes(1);
    });
});

describe('apiCore.makeRequest signal forwarding', () => {
    afterEach(() => {
        vi.unstubAllGlobals();
    });

    it('passes a signal to fetch that the caller can abort', async () => {
        const fetchMock = abortableFetch();
        vi.stubGlobal('fetch', fetchMock);
        const caller = new AbortController();

        const pending = apiCore.makeRequest('/x', { signal: caller.signal });
        // The regression: makeRequest used to replace the caller signal with its
        // own, so aborting here never reached fetch and this would hang.
        caller.abort();

        await expect(pending).rejects.toMatchObject({ name: 'AbortError' });
        expect(fetchMock).toHaveBeenCalledTimes(1);
    });

    it('reports a caller abort as an abort, not a phantom 408 timeout', async () => {
        vi.stubGlobal('fetch', abortableFetch());
        const caller = new AbortController();
        const pending = apiCore.makeRequest('/x', { signal: caller.signal });
        caller.abort();
        await expect(pending).rejects.toSatisfy(
            err => err.name === 'AbortError' && err.status !== 408
        );
    });

    it('still reports a real timeout as 408 when no caller signal is given', async () => {
        vi.stubGlobal('fetch', abortableFetch());
        // 1ms timeout, no caller signal — the timeout controller must still fire.
        await expect(apiCore.makeRequest('/x', { timeout: 1 })).rejects.toMatchObject({
            status: 408,
        });
    });

    it('hands fetch a live combined signal and leaves other options intact', async () => {
        // Sampled INSIDE the call: makeRequest aborts its timeout controller in a
        // finally to release listeners, so the signal is aborted once it returns.
        let seen;
        const fetchMock = vi.fn(async (_url, opts) => {
            seen = { signal: opts.signal, aborted: opts.signal.aborted, method: opts.method };
            return jsonResponse();
        });
        vi.stubGlobal('fetch', fetchMock);
        const caller = new AbortController();
        await apiCore.makeRequest('/x', { signal: caller.signal, method: 'GET' });
        expect(seen.signal).toBeInstanceOf(AbortSignal);
        expect(seen.aborted).toBe(false);
        expect(seen.method).toBe('GET');
    });
});

describe('describeError — validation failures name their fields', () => {
    const validation = details => ({
        success: false,
        message: 'Validation error',
        error_code: 'VALIDATION_ERROR',
        data: details,
    });

    it('names the missing field instead of saying only "Validation error"', () => {
        const msg = describeError(
            validation([{ type: 'missing', loc: ['body', 'tmdb_id'], msg: 'Field required' }])
        );
        expect(msg).toContain('tmdb_id');
        expect(msg).toContain('Field required');
    });

    it('strips the request-section prefix FastAPI prepends', () => {
        const msg = describeError(
            validation([{ loc: ['body', 'tmdb_id'], msg: 'Field required' }])
        );
        expect(msg).not.toContain('body.');
        expect(msg).toContain('tmdb_id:');
    });

    it('keeps a nested path readable', () => {
        const msg = describeError(
            validation([{ loc: ['body', 'gdrive_uploads', 0, 'folder_id'], msg: 'Field required' }])
        );
        expect(msg).toContain('gdrive_uploads.0.folder_id');
    });

    it('caps the list and says how many were hidden', () => {
        const many = ['a', 'b', 'c', 'd', 'e'].map(f => ({
            loc: ['body', f],
            msg: 'Field required',
        }));
        const msg = describeError(validation(many));
        expect(msg).toContain('(+2 more)');
        expect(msg).not.toContain('e:');
    });

    it('leaves non-validation errors exactly as they are', () => {
        expect(
            describeError({ message: 'Google Drive rename failed', error_code: 'DRIVE_RENAME' })
        ).toBe('Google Drive rename failed');
    });

    it('falls back to the base message when data is not a list', () => {
        expect(
            describeError({
                message: 'Validation error',
                error_code: 'VALIDATION_ERROR',
                data: 'nope',
            })
        ).toBe('Validation error');
    });

    it('returns empty for a payload with nothing useful', () => {
        expect(describeError(undefined)).toBe('');
        expect(describeError({})).toBe('');
    });
});

describe('describeError — malformed validation details', () => {
    const validation = details => ({
        message: 'Validation error',
        error_code: 'VALIDATION_ERROR',
        data: details,
    });

    it('falls back to the base message for an empty detail record', () => {
        expect(describeError(validation([{}]))).toBe('Validation error');
    });

    it('ignores entries with a non-string or empty msg', () => {
        expect(describeError(validation([{ loc: ['body', 'x'], msg: '' }]))).toBe(
            'Validation error'
        );
        expect(describeError(validation([{ loc: ['body', 'x'], msg: 42 }]))).toBe(
            'Validation error'
        );
        expect(describeError(validation([null, undefined]))).toBe('Validation error');
    });

    it('still names the good entries when one is malformed', () => {
        const msg = describeError(
            validation([{}, { loc: ['body', 'tmdb_id'], msg: 'Field required' }])
        );
        expect(msg).toContain('tmdb_id: Field required');
        expect(msg).not.toContain('is invalid');
    });
});

describe('apiCore.fresh', () => {
    let settle;
    beforeEach(() => {
        apiCore.clearCache();
        settle = [];
        vi.stubGlobal(
            'fetch',
            vi.fn(() => new Promise(resolve => settle.push(v => resolve(jsonResponse({ v })))))
        );
    });
    afterEach(() => vi.unstubAllGlobals());
    const read = () => apiCore.get('/figures');

    it('asks the server although the answer is cached, and caches the new one', async () => {
        const first = read();
        settle[0](1);
        await first;

        const again = apiCore.fresh(read);
        settle[1](2);

        expect(await again).toEqual({ v: 2 });
        expect(await read()).toEqual({ v: 2 });
        expect(fetch).toHaveBeenCalledTimes(2);
    });

    it('does not join an open request, whose late answer never replaces the newer one', async () => {
        const early = read();
        const fresh = apiCore.fresh(read);
        const joined = read();

        settle[1](2);
        expect(await fresh).toEqual({ v: 2 });
        expect(await joined).toEqual({ v: 2 });
        settle[0](1);
        expect(await early).toEqual({ v: 1 });

        expect(await read()).toEqual({ v: 2 });
        expect(fetch).toHaveBeenCalledTimes(2);
    });

    it('is the request later reads join, also once the older one has ended', async () => {
        const uncached = () => apiCore.get('/figures', { useCache: false });
        const early = uncached();
        const fresh = apiCore.fresh(uncached);
        settle[0](1);
        await early;

        const joined = uncached();
        settle[1](2);
        expect(await Promise.all([fresh, joined])).toEqual([{ v: 2 }, { v: 2 }]);
        expect(fetch).toHaveBeenCalledTimes(2);
    });

    it('covers only the requests its function starts, also when that function throws', async () => {
        expect(() =>
            apiCore.fresh(() => {
                throw new Error('no');
            })
        ).toThrow('no');

        const pair = [read(), read()];
        settle[0](1);
        await Promise.all(pair);
        expect(fetch).toHaveBeenCalledTimes(1);
    });
});
