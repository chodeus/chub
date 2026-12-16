import { useState, useCallback, useEffect, useRef } from 'react';
import { useToast } from '../../contexts/ToastContext.jsx';
import { postersAPI } from '../../utils/api/posters.js';
import { ORPHAN_DELETE_ERRORS, readKometaAssets } from './cleanarrRequests.js';

/** The Kometa scan's stale and orphan lists, their reload and the one-row orphan delete, plus the page-alive token. */
export const useKometaAssetLists = () => {
    const toast = useToast();
    // The raw stale list, not a rating_key map: the cached Plex rating_key drifts from
    // the live bundle scan, so the page matches entries against the bundles itself.
    const [staleItems, setStaleItems] = useState([]);
    const [orphans, setOrphans] = useState([]);

    // Cancelled on unmount: no job watch or Kometa read may start after it. Declared
    // above the load effect so a StrictMode remount re-arms it before loading.
    const pageAliveRef = useRef(null);
    useEffect(() => {
        const token = { cancelled: false };
        pageAliveRef.current = token;
        return () => {
            token.cancelled = true;
        };
    }, []);

    // A newer load cancels an older one, so a slow read never lands last. setState
    // only inside .then keeps it callable from an effect (see useModuleExecution).
    const kometaLoadRef = useRef(null);
    const loadKometaAssets = useCallback(
        (force = false) => {
            // A late caller, such as a delete answering after unmount, must not start a scan.
            if (pageAliveRef.current?.cancelled) return Promise.resolve();
            if (kometaLoadRef.current) kometaLoadRef.current.cancelled = true;
            const token = { cancelled: false };
            kometaLoadRef.current = token;
            return readKometaAssets(force, token).then(
                data => {
                    token.settled = true;
                    if (token.cancelled || !data) return;
                    setStaleItems(data.stale || []);
                    if (data.unlisted?.length) toast.warning(data.unlisted.join(' '));
                    // null: the orphans could not be checked, so the old list stays
                    if (data.orphans === null) toast.error(data.orphan_error);
                    else setOrphans(data.orphans || []);
                },
                () => {
                    token.settled = true;
                    // Keep the old lists: emptied ones would read as "all cleaned up".
                    if (!token.cancelled)
                        toast.error('Could not refresh the stale and orphan lists');
                }
            );
        },
        [toast]
    );

    useEffect(() => {
        loadKometaAssets();
        return () => {
            if (kometaLoadRef.current) kometaLoadRef.current.cancelled = true;
        };
    }, [loadKometaAssets]);

    // One row delete at a time: each answer is the list after ITS delete, so two in
    // flight could land out of order and bring back a row the other one removed.
    const [orphanDeleteBusy, setOrphanDeleteBusy] = useState(false);

    const deleteOrphan = async path => {
        setOrphanDeleteBusy(true);
        let left;
        let answered = true;
        try {
            const res = await postersAPI.deleteKometaOrphan(path);
            left = res?.data?.orphans;
            toast.success('Orphan deleted');
        } catch (err) {
            // No body means no answer: a timeout or a network failure.
            answered = Boolean(err?.data);
            left = err?.data?.data?.orphans;
            toast.error(ORPHAN_DELETE_ERRORS[err?.status] || 'Failed to delete orphan');
        } finally {
            setOrphanDeleteBusy(false);
        }
        // An answer without a list (503) could not check anything: keep this one.
        if (Array.isArray(left)) setOrphans(left);
        // Rescan when no answer came back (a timeout can follow a delete that did
        // happen), or when a read still running started before this delete.
        const readPending = kometaLoadRef.current && !kometaLoadRef.current.settled;
        if (!answered || readPending) loadKometaAssets(true);
    };

    return { staleItems, orphans, pageAliveRef, loadKometaAssets, orphanDeleteBusy, deleteOrphan };
};
