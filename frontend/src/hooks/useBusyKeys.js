import { useCallback, useState } from 'react';

/** The keys with a request under way; `start` and `stop` are stable. */
export const useBusyKeys = () => {
    const [keys, setKeys] = useState(() => new Set());
    const start = useCallback(key => setKeys(prev => new Set(prev).add(key)), []);
    const stop = useCallback(
        key =>
            setKeys(prev => {
                const next = new Set(prev);
                next.delete(key);
                return next;
            }),
        []
    );
    return { isBusy: key => keys.has(key), start, stop };
};
