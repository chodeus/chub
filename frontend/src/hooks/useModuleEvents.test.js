/** Guards that a connect resuming after teardown cannot leak an EventSource. */
import { renderHook, act } from '@testing-library/react';

vi.mock('../utils/api/streamAuth.js', () => {
    const state = { resolve: null };
    return {
        ensureStreamToken: () =>
            new Promise(resolve => {
                state.resolve = resolve;
            }),
        __state: state,
    };
});

const streamAuth = await import('../utils/api/streamAuth.js');
const { useModuleEvents } = await import('./useModuleEvents.js');

const opened = [];

class FakeEventSource {
    constructor(url) {
        this.url = url;
        this.closed = false;
        opened.push(this);
    }
    close() {
        this.closed = true;
    }
}

beforeEach(() => {
    opened.length = 0;
    streamAuth.__state.resolve = null;
    vi.stubGlobal('EventSource', FakeEventSource);
});

afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
});

/** The hook with its stream open, on fake timers. */
const connected = async onStatusChange => {
    vi.useFakeTimers();
    const { unmount } = renderHook(() => useModuleEvents({ onStatusChange }));
    await act(async () => streamAuth.__state.resolve('stream-token'));
    const [stream] = opened;
    const send = (module, status) =>
        act(() =>
            stream.onmessage({ data: JSON.stringify({ event: 'status_change', module, status }) })
        );
    return { stream, send, unmount };
};

describe('useModuleEvents', () => {
    it('opens no connection when the token resolves after unmount', async () => {
        const { unmount } = renderHook(() => useModuleEvents());
        unmount();

        await act(async () => streamAuth.__state.resolve('stream-token'));

        expect(opened).toHaveLength(0);
    });

    it('opens no connection when the hook is disabled during the token mint', async () => {
        const { rerender } = renderHook(({ enabled }) => useModuleEvents({ enabled }), {
            initialProps: { enabled: true },
        });
        rerender({ enabled: false });

        await act(async () => streamAuth.__state.resolve('stream-token'));

        expect(opened).toHaveLength(0);
    });

    it('reports disconnected until the replacement stream opens', async () => {
        const { result, rerender } = renderHook(({ enabled }) => useModuleEvents({ enabled }), {
            initialProps: { enabled: true },
        });
        await act(async () => streamAuth.__state.resolve('stream-token'));
        act(() => opened[0].onopen());
        expect(result.current.isConnected).toBe(true);

        rerender({ enabled: false });
        rerender({ enabled: true });

        // The replacement is still awaiting its token; liveness must not carry over.
        expect(result.current.isConnected).toBe(false);
    });

    it('reports the states sent together as one list, and later ones as the next', async () => {
        const onStatusChange = vi.fn();
        const { stream, send } = await connected(onStatusChange);

        send('nohl', 'success');
        send('labelarr', 'running');
        expect(onStatusChange).not.toHaveBeenCalled();
        act(() => vi.advanceTimersByTime(100));
        stream.onmessage({ data: 'keepalive' });
        send('labelarr', 'success');
        act(() => vi.advanceTimersByTime(100));

        const seen = onStatusChange.mock.calls.map(([events]) =>
            events.map(({ module, status }) => [module, status])
        );
        expect(seen).toEqual([
            [
                ['nohl', 'success'],
                ['labelarr', 'running'],
            ],
            [['labelarr', 'success']],
        ]);
    });

    it('reports nothing once the hook is unmounted', async () => {
        const onStatusChange = vi.fn();
        const { send, unmount } = await connected(onStatusChange);

        send('nohl', 'success');
        unmount();
        vi.advanceTimersByTime(1000);

        expect(onStatusChange).not.toHaveBeenCalled();
    });

    it('closes the connection it opened when the hook unmounts', async () => {
        const { unmount } = renderHook(() => useModuleEvents());
        await act(async () => streamAuth.__state.resolve('stream-token'));
        expect(opened).toHaveLength(1);

        unmount();

        expect(opened[0].closed).toBe(true);
    });
});
