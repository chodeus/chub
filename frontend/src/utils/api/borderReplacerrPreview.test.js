/** The border preview waits while the server asks Plex for its rules, past the 30s default. */
import { borderReplacerrAPI } from './border_replacerr.js';

afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
});

it('keeps a preview request open past 30 s and gives up at 2 minutes', async () => {
    vi.useFakeTimers();
    let signal;
    vi.stubGlobal(
        'fetch',
        vi.fn((_url, opts) => {
            signal = opts.signal;
            return new Promise(() => {});
        })
    );

    borderReplacerrAPI.generatePreview().catch(() => {});
    await vi.advanceTimersByTimeAsync(31000);
    const openAt31s = !signal.aborted;
    await vi.advanceTimersByTimeAsync(90000);

    expect([openAt31s, signal.aborted]).toEqual([true, true]);
});
