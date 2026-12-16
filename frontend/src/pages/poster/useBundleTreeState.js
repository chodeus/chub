import { useState, useMemo, useCallback, useEffect } from 'react';

// v3: tree identity is bundle_path; a persisted v2 `selected` has no bundlePath
// and strands the mobile layout with no way back to the list.
const STATE_KEY = 'chub_cleanarr_state_v3';
const loadPersistedState = () => {
    try {
        const raw = localStorage.getItem(STATE_KEY);
        return raw ? JSON.parse(raw) : {};
    } catch {
        return {};
    }
};

/** The tree's tab, search, expansion and selection, and the ticked variants; tab, expansion and selection are saved. */
export const useBundleTreeState = () => {
    const persisted = useMemo(() => loadPersistedState(), []);
    // Tab + search on the left pane.
    const [tab, setTab] = useState(persisted.tab || 'all');
    const [search, setSearch] = useState('');

    // Tree expansion (persisted so the user's open branches survive a reload).
    const [expandedShows, setExpandedShows] = useState(
        () => new Set(persisted.expandedShows || [])
    );
    const [expandedSeasons, setExpandedSeasons] = useState(
        () => new Set(persisted.expandedSeasons || [])
    );

    // Selected tree node, keyed by bundle_path: unanchored bundles all share rating_key null.
    //   { kind: 'show' | 'season' | 'episode', bundlePath, season?, episode? }
    const [selected, setSelected] = useState(persisted.selected || null);

    // Per-variant bulk selection (checkbox on bloat tiles).
    const [selectedPaths, setSelectedPaths] = useState(() => new Set());

    // Persist view/tree state (tab, expansion, selection).
    useEffect(() => {
        try {
            localStorage.setItem(
                STATE_KEY,
                JSON.stringify({
                    tab,
                    expandedShows: [...expandedShows],
                    expandedSeasons: [...expandedSeasons],
                    selected,
                })
            );
        } catch {
            // ignore quota / private mode failures
        }
    }, [tab, expandedShows, expandedSeasons, selected]);

    const toggleShow = useCallback(rk => {
        setExpandedShows(prev => {
            const next = new Set(prev);
            if (next.has(rk)) next.delete(rk);
            else next.add(rk);
            return next;
        });
    }, []);

    const toggleSeason = useCallback((rk, n) => {
        const key = `${rk}:${n}`;
        setExpandedSeasons(prev => {
            const next = new Set(prev);
            if (next.has(key)) next.delete(key);
            else next.add(key);
            return next;
        });
    }, []);

    const selectNode = useCallback(node => {
        setSelected(node);
        setSelectedPaths(new Set());
    }, []);

    const toggleSelect = useCallback(variant => {
        setSelectedPaths(prev => {
            const next = new Set(prev);
            if (next.has(variant.path)) next.delete(variant.path);
            else next.add(variant.path);
            return next;
        });
    }, []);

    const clearSelection = () => setSelectedPaths(new Set());

    return {
        tab,
        setTab,
        search,
        setSearch,
        expandedShows,
        expandedSeasons,
        selected,
        selectedPaths,
        setSelectedPaths,
        toggleShow,
        toggleSeason,
        selectNode,
        toggleSelect,
        clearSelection,
    };
};
