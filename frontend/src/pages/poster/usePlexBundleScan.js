import { useState, useMemo, useCallback, useEffect, useRef } from 'react';
import { useApiData } from '../../hooks/useApiData.js';
import { useLatestRef } from '../../hooks/useLatestRef.js';
import { postersAPI } from '../../utils/api/posters.js';
import { pollJobUntilDone } from '../../utils/jobPoll.js';
import { buildBundleTree } from './bundleTree.js';

const PAGE_SIZE = 500; // master-detail needs the full bundle list client-side

/** The Plex bundle scan: the cached read, Run scan's job, the bundles less local deletes, and their trees. */
export const usePlexBundleScan = () => {
    // Session-only, never persisted: a return visit shows the server's cached scan if it
    // holds one, else "Ready to scan"; the page never starts a walk on mount.
    const [hasScanned, setHasScanned] = useState(false);
    const hasScannedRef = useLatestRef(hasScanned);

    // True while a background scan job is enqueued + polling (drives the
    // "Scanning…" spinner now that the walk no longer blocks the request).
    const [scanning, setScanning] = useState(false);

    // Variant paths deleted since the last scan, hidden without a full rescan; refreshScan
    // unhides the ones hidden when it started, once its fresh scan lands.
    const [deletedPaths, setDeletedPaths] = useState(() => new Set());
    const deletedRef = useLatestRef(deletedPaths);

    const byMedia = useApiData({
        apiFunction: useCallback(async () => {
            // The endpoint returns at most 500 bundles a page: page through `total`, since the
            // tabs filter the full list here. Later pages reuse the server's cached scan.
            const first = await postersAPI.listPlexMetadataByMedia({
                limit: PAGE_SIZE,
                offset: 0,
            });
            const payload = first?.data || {};
            const total = payload.total ?? (payload.bundles?.length || 0);
            const all = [...(payload.bundles || [])];
            for (let off = PAGE_SIZE; off < total; off += PAGE_SIZE) {
                const next = await postersAPI.listPlexMetadataByMedia({
                    limit: PAGE_SIZE,
                    offset: off,
                });
                all.push(...(next?.data?.bundles || []));
            }
            return { ...first, data: { ...payload, bundles: all } };
        }, []),
        dependencies: [],
        options: { showErrorToast: false, immediate: false },
    });

    const bundles = useMemo(() => {
        const raw = byMedia.data?.data?.bundles || [];
        if (deletedPaths.size === 0) return raw;
        return raw.map(b => {
            const orig = b.variants || [];
            const variants = orig.filter(v => !deletedPaths.has(v.path));
            return variants.length === orig.length ? b : { ...b, variants };
        });
    }, [byMedia.data, deletedPaths]);
    const stats = useMemo(() => {
        const raw = byMedia.data?.data?.stats || null;
        if (!raw || deletedPaths.size === 0) return raw;
        let dVariants = 0;
        let dBloat = 0;
        let dSize = 0;
        for (const b of byMedia.data?.data?.bundles || []) {
            for (const v of b.variants || []) {
                if (!deletedPaths.has(v.path)) continue;
                dVariants += 1;
                if (!v.active && (v.cls?.source || 'uploads') !== 'plex') dBloat += 1;
                dSize += v.size || 0;
            }
        }
        return {
            ...raw,
            variant_count: Math.max(0, (raw.variant_count || 0) - dVariants),
            bloat_count: Math.max(0, (raw.bloat_count || 0) - dBloat),
            bloat_size: Math.max(0, (raw.bloat_size || 0) - dSize),
        };
    }, [byMedia.data, deletedPaths]);
    // PhotoTranscoder cache lives outside every bundle, so local deletes never change it;
    // this page only shows it: Plex Maintenance cleans it.
    const transcoder = byMedia.data?.data?.transcoder || null;
    const loading = byMedia.isLoading;

    // On mount, read the server's cached scan: scan_required and no bundles when none is
    // cached, never the walk. A return visit shows the last scan at once.
    useEffect(() => {
        byMedia.refresh();
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, []);

    // Show results once a cached scan has bundles. Render-time state sync (React's
    // sanctioned pattern): the guard flips once, so it does not loop.
    if (!hasScanned && (byMedia.data?.data?.bundles?.length || 0) > 0) {
        setHasScanned(true);
    }

    // Build all trees once per scan payload.
    const bundleTrees = useMemo(() => {
        const m = new Map();
        for (const b of bundles) m.set(b.bundle_path, buildBundleTree(b));
        return m;
    }, [bundles]);

    // Run scan enqueues a `plex_metadata_scan` job, polls it, then rereads the cache; a
    // newer scan or unmount cancels the poll through activeScanRef.
    const activeScanRef = useRef(null);
    useEffect(
        () => () => {
            if (activeScanRef.current) activeScanRef.current.cancelled = true;
        },
        []
    );

    const refreshScan = useCallback(async () => {
        if (!hasScanned) setHasScanned(true);
        // Kept hidden until the fresh scan lands; a delete made meanwhile stays hidden.
        const hiddenAtStart = deletedRef.current;
        if (activeScanRef.current) activeScanRef.current.cancelled = true;
        const token = { cancelled: false };
        activeScanRef.current = token;
        setScanning(true);
        try {
            const res = await postersAPI.enqueuePlexMetadataScan();
            const jobId = res?.data?.job_id;
            if (jobId) await pollJobUntilDone(jobId, token);
        } catch {
            // Enqueue/poll failed — fall through and read whatever is cached.
        } finally {
            if (!token.cancelled) setScanning(false);
        }
        if (token.cancelled || !(await byMedia.refresh())) return;
        setDeletedPaths(prev => new Set([...prev].filter(p => !hiddenAtStart.has(p))));
    }, [byMedia, hasScanned, deletedRef]);

    return {
        hasScanned,
        hasScannedRef,
        scanning,
        setDeletedPaths,
        byMedia,
        bundles,
        stats,
        transcoder,
        loading,
        bundleTrees,
        refreshScan,
    };
};
