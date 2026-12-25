import { useMemo, useState } from 'react';

const libNorm = title => (title || '').trim().toLowerCase();
const titleOf = lib => (typeof lib === 'string' ? lib : lib.title);

/** The ticked libraries of a Plex card before they are saved; the card owns it so a collapse keeps the ticks. */
export const useLibraryDraft = plexLibraries => {
    const persistedEnabled = useMemo(() => {
        const s = new Set();
        (plexLibraries || []).forEach(lib => {
            // A string (legacy) or an object without an explicit false is enabled.
            if (typeof lib === 'string' || lib.enabled !== false) s.add(libNorm(titleOf(lib)));
        });
        return s;
    }, [plexLibraries]);
    // Reset during render when a load or refresh changes the set: an effect would trip
    // react-hooks/set-state-in-effect.
    const [libDraft, setLibDraft] = useState(persistedEnabled);
    const [libSource, setLibSource] = useState(persistedEnabled);
    if (libSource !== persistedEnabled) {
        setLibSource(persistedEnabled);
        setLibDraft(persistedEnabled);
    }
    const isDirty = useMemo(() => {
        if (libDraft.size !== persistedEnabled.size) return true;
        for (const t of libDraft) if (!persistedEnabled.has(t)) return true;
        return false;
    }, [libDraft, persistedEnabled]);

    const isTicked = title => libDraft.has(libNorm(title));
    const toggle = title =>
        setLibDraft(prev => {
            const next = new Set(prev);
            const k = libNorm(title);
            if (next.has(k)) next.delete(k);
            else next.add(k);
            return next;
        });
    const tickedTitles = () => (plexLibraries || []).map(titleOf).filter(isTicked);

    return { isDirty, isTicked, toggle, tickedTitles };
};
