import { useState, useMemo, useCallback } from 'react';
import { useStreamToken } from '../../hooks/useStreamToken.js';
import { useIsMobile } from '../../hooks/useIsMobile.js';
import { useToast } from '../../contexts/ToastContext.jsx';
import { postersAPI } from '../../utils/api/posters.js';
import Spinner from '../../components/ui/Spinner.jsx';
import CleanarrModeBar, { MODE_META } from './CleanarrModeBar.jsx';
import { attributeStale, detailFor, variantSource } from './bundleTree.js';
import { VARIANT_DELETE_ERRORS, deleteVariants, variantDeleteSummary } from './cleanarrRequests.js';
import BundleTreePane from './BundleTreePane.jsx';
import BundleDetailPane from './BundleDetailPane.jsx';
import CleanarrToolbar from './CleanarrToolbar.jsx';
import CleanarrSplit from './CleanarrSplit.jsx';
import {
    SetActiveConfirm,
    RunConfirm,
    BulkDeleteConfirm,
    OrphanDeleteConfirm,
    MakeActiveConfirm,
} from './CleanarrConfirmModals.jsx';
import { LiveLogModal, VariantPreviewModal } from './CleanarrModals.jsx';
import { StaleDuplicatesList, OrphanedAssetsList } from './KometaAssetLists.jsx';
import { useKometaAssetLists } from './useKometaAssetLists.js';
import { useCleanupJobs } from './useCleanupJobs.js';
import { useBundleTreeState } from './useBundleTreeState.js';
import { usePlexBundleScan } from './usePlexBundleScan.js';

// ---------------------------------------------------------------------------
// Main page
// ---------------------------------------------------------------------------
const PosterCleanarrPage = () => {
    const toast = useToast();
    useStreamToken(); // re-render thumbnails once the stream token is ready
    const isMobile = useIsMobile();

    // Action-bar state (global bulk cleanup flow — Report/Move/Remove).
    const [mode, setMode] = useState('report');
    const [cleanBloat, setCleanBloat] = useState(true);
    const [cleanStale, setCleanStale] = useState(false);
    const [cleanOrphan, setCleanOrphan] = useState(false);
    // Narrow the bloat pass to Kometa overlay images only (matched by EXIF tag),
    // sparing user-uploaded customs. Only applies when bloat is running.
    const [cleanOverlaysOnly, setCleanOverlaysOnly] = useState(false);

    const { staleItems, orphans, pageAliveRef, loadKometaAssets, orphanDeleteBusy, deleteOrphan } =
        useKometaAssetLists();
    const { liveJobId, setLiveJobId, isEnqueuing, startCleanupJob } = useCleanupJobs(
        pageAliveRef,
        loadKometaAssets
    );

    const {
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
    } = usePlexBundleScan();

    const {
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
    } = useBundleTreeState();

    // Modals.
    const [previewTarget, setPreviewTarget] = useState(null);
    const [confirmSetActive, setConfirmSetActive] = useState(null);
    const [confirmRemove, setConfirmRemove] = useState(false);
    // { path } for one orphan, { all: true } for the whole orphan pass.
    const [confirmOrphanDelete, setConfirmOrphanDelete] = useState(null);

    const { staleByBundle, unmatchedStale } = useMemo(
        () => attributeStale(staleItems, bundles),
        [staleItems, bundles]
    );

    const detail = useMemo(
        () => detailFor(selected, bundles, bundleTrees),
        [selected, bundles, bundleTrees]
    );

    // Restore and Clear: the restore directory alone, no passes.
    const runRestoreDir = useCallback(async () => {
        // Only a fresh scan knows what came back, even from a part-failed Restore:
        // on any end, rescan if the page holds a scan.
        const rescan = mode === 'restore' ? () => hasScannedRef.current && refreshScan() : null;
        await startCleanupJob({ mode }, MODE_META[mode].label, rescan);
    }, [mode, hasScannedRef, refreshScan, startCleanupJob]);

    const executeCleanup = useCallback(async () => {
        const meta = MODE_META[mode];
        if (!meta || !meta.action) return;
        if (!meta.passes) return runRestoreDir();
        const body = { mode };
        if (selectedPaths.size > 0) body.target_paths = Array.from(selectedPaths);
        // Bloat: when unchecked, force the harmless "nothing" mode so the
        // job skips Plex-variant deletion but can still run stale/orphan.
        body.mode = cleanBloat ? mode : 'nothing';
        body.stale_duplicates_enabled = cleanStale;
        body.orphan_assets_enabled = cleanOrphan;
        if (cleanStale) body.stale_duplicates_mode = mode;
        if (cleanOrphan) body.orphan_assets_mode = mode;
        // Overlays-only narrows the bloat pass to Kometa overlay images;
        // only meaningful when bloat is actually running.
        body.overlays_only = cleanBloat && cleanOverlaysOnly;
        // Selected variants leave the list on success unless Overlays only could skip
        // some; any other bloat run rescans a held scan, the one record of what is left.
        const targets = body.target_paths;
        const exact = targets && !body.overlays_only;
        const onEnd = cleanBloat
            ? status => {
                  if (exact && status === 'success')
                      setDeletedPaths(prev => new Set([...prev, ...targets]));
                  else if (hasScannedRef.current) refreshScan();
              }
            : null;
        if (await startCleanupJob(body, meta.label, onEnd)) setSelectedPaths(new Set());
    }, [
        mode,
        cleanBloat,
        cleanStale,
        cleanOrphan,
        cleanOverlaysOnly,
        selectedPaths,
        setSelectedPaths,
        setDeletedPaths,
        hasScannedRef,
        refreshScan,
        startCleanupJob,
        runRestoreDir,
    ]);

    // The orphan pass alone, in remove mode: the job re-checks every asset
    // against the library, so it acts on the current set, not this list.
    const deleteAllOrphans = () =>
        startCleanupJob(
            {
                mode: 'nothing',
                orphan_assets_enabled: true,
                orphan_assets_mode: 'remove',
                stale_duplicates_enabled: false,
                overlays_only: false,
            },
            'Orphan cleanup',
            null
        );

    const plexBusyEmpty = (scanning || loading) && bundles.length === 0;
    // The server holds no scan (a scan that could not read Plex caches none).
    const scanMissing = Boolean(byMedia.data?.data?.scan_required);
    // Folders the last scan could not list; kept until the next scan
    const scanWarnings = byMedia.data?.data?.warnings || [];
    // A Plex scan in hand: the stale items it matches show on their bundles instead.
    const plexShown = hasScanned && !byMedia.error && !plexBusyEmpty && !scanMissing;
    const staleListed = plexShown ? unmatchedStale : staleItems;

    const runCleanup = () => {
        // Report mode is the UI scan — populate tiles, don't enqueue a backend
        // job (the log dialog doesn't tail, so it adds no value over refresh).
        if (mode === 'report') {
            refreshScan();
            loadKometaAssets(true);
            return;
        }
        if (MODE_META[mode]?.confirm) {
            setConfirmRemove(true);
            return;
        }
        executeCleanup();
    };

    const handleDeleteVariant = async variant => {
        try {
            await postersAPI.deletePlexMetadataVariant(variant.path);
            toast.success('Variant deleted');
            setPreviewTarget(null);
            setDeletedPaths(prev => {
                const next = new Set(prev);
                next.add(variant.path);
                return next;
            });
        } catch (err) {
            toast.error(VARIANT_DELETE_ERRORS[err?.status] || 'Failed to delete variant');
            // The tile's "active" flag came from a cached scan that Plex has moved past
            if (err?.status === 409) refreshScan();
        }
    };

    // ---- Per-item bulk actions (right-pane action bar) ----
    const [bulkBusy, setBulkBusy] = useState(false);
    const [confirmBulkDelete, setConfirmBulkDelete] = useState(false);
    const [confirmMakeActive, setConfirmMakeActive] = useState(null);

    const deleteSelected = async () => {
        if (bulkBusy || selectedPaths.size === 0) return;
        setBulkBusy(true);
        const result = await deleteVariants([...selectedPaths]);
        const succeeded = result.deleted;
        setBulkBusy(false);
        setSelectedPaths(new Set());
        if (succeeded.size > 0) {
            setDeletedPaths(prev => {
                const next = new Set(prev);
                for (const p of succeeded) next.add(p);
                return next;
            });
        }
        if (result.inUse || result.failed) toast.error(variantDeleteSummary('Deleted ', result));
        else toast.success(`Deleted ${succeeded.size} variant${succeeded.size === 1 ? '' : 's'}`);
        if (result.inUse) refreshScan();
    };

    // "Make active & delete rest": user ticks exactly one bloat variant, we
    // promote it to active in Plex and delete every other non-active,
    // non-plex variant in the current detail scope.
    const makeActiveAndDeleteRest = async () => {
        if (bulkBusy || !detail || !confirmMakeActive) return;
        const { keepPath } = confirmMakeActive;
        const keepVariant = detail.variants.find(v => v.path === keepPath);
        if (!keepVariant) {
            toast.error('Selected variant not found — rescan and retry');
            return;
        }
        setBulkBusy(true);
        setConfirmMakeActive(null);
        try {
            await postersAPI.setPlexMetadataActive(detail.bundle.rating_key, keepPath);
        } catch {
            setBulkBusy(false);
            toast.error('Failed to set active poster in Plex');
            return;
        }
        // After swapping active, every formerly-active OR formerly-bloat
        // non-plex variant (except the kept one) becomes deletable.
        const toDelete = detail.variants
            .filter(v => v.path !== keepPath && variantSource(v) !== 'plex')
            .map(v => v.path);
        const result = await deleteVariants(toDelete);
        const ok = result.deleted.size;
        setBulkBusy(false);
        setSelectedPaths(new Set());
        if (result.inUse || result.failed)
            toast.error(variantDeleteSummary('Promoted active; deleted ', result));
        else toast.success(`Promoted active; deleted ${ok} variant${ok === 1 ? '' : 's'}`);
        refreshScan();
    };

    const handleSetActiveRequest = (variant, bundle) => {
        setConfirmSetActive({ variant, bundle });
    };

    const handleSetActive = async () => {
        if (!confirmSetActive) return;
        const { variant, bundle } = confirmSetActive;
        try {
            await postersAPI.setPlexMetadataActive(bundle.rating_key, variant.path);
            toast.success('Active poster updated in Plex');
            setConfirmSetActive(null);
            setPreviewTarget(null);
            refreshScan();
        } catch {
            toast.error('Failed to update active poster');
        }
    };

    return (
        <div className="flex flex-col gap-4">
            <CleanarrToolbar
                hasScanned={hasScanned}
                stats={stats}
                staleItems={staleItems}
                transcoder={transcoder}
                plexShown={plexShown}
                unmatchedStale={unmatchedStale}
                orphans={orphans}
            />

            <CleanarrModeBar
                mode={mode}
                onModeChange={setMode}
                bloat={cleanBloat}
                onBloatChange={setCleanBloat}
                stale={cleanStale}
                onStaleChange={setCleanStale}
                orphan={cleanOrphan}
                onOrphanChange={setCleanOrphan}
                overlaysOnly={cleanOverlaysOnly}
                onOverlaysOnlyChange={setCleanOverlaysOnly}
                selectedCount={selectedPaths.size}
                onClearSelection={clearSelection}
                scanning={scanning || loading}
                enqueuing={isEnqueuing}
                hasScanned={hasScanned}
                onRun={runCleanup}
            />

            {scanWarnings.length > 0 && (
                <div
                    role="status"
                    className="p-3 rounded-lg bg-warning/10 border border-warning/20 text-sm text-fg-muted"
                >
                    {scanWarnings.map(warning => (
                        <div key={warning}>
                            <span className="material-symbols-outlined text-warning align-middle mr-1 text-base">
                                warning
                            </span>
                            {warning}
                        </div>
                    ))}
                </div>
            )}

            {/* Scan empty / loading / loaded states */}
            {!hasScanned ? (
                <div className="text-center py-16 px-6 rounded-lg border border-border-light bg-surface-alt text-sm text-fg-subtle">
                    <span className="material-symbols-outlined text-3xl mb-2 block opacity-60">
                        cleaning_services
                    </span>
                    <p className="text-fg font-medium mb-1">Ready to scan</p>
                    <p>
                        In Report mode, click <span className="font-semibold">Run scan</span> above
                        to scan Plex metadata. Walks every <code>.bundle</code> under{' '}
                        <code>/plex</code>; can take a minute on large libraries.
                    </p>
                </div>
            ) : byMedia.error ? (
                <div className="text-center py-16 px-6 rounded-lg border border-error/40 bg-error/10 text-error text-sm">
                    Couldn&apos;t read Plex metadata:{' '}
                    {byMedia.error?.message || String(byMedia.error)}.
                </div>
            ) : plexBusyEmpty ? (
                <Spinner size="medium" text="Scanning Plex metadata..." center />
            ) : bundles.length === 0 ? (
                <div className="text-center py-16 text-fg-subtle">
                    {scanMissing ? (
                        <>
                            The last scan returned no result (Plex&apos;s database may be busy). In
                            Report mode, click <span className="font-semibold">Run scan</span> to
                            try again.
                        </>
                    ) : scanWarnings.length > 0 ? (
                        'No poster variants found in the folders that could be listed.'
                    ) : (
                        'No poster variants found. Plex metadata looks clean.'
                    )}
                </div>
            ) : (
                <CleanarrSplit
                    isMobile={isMobile}
                    selected={selected}
                    treePane={
                        <BundleTreePane
                            bundles={bundles}
                            bundleTrees={bundleTrees}
                            staleByBundle={staleByBundle}
                            isMobile={isMobile}
                            tab={tab}
                            setTab={setTab}
                            search={search}
                            setSearch={setSearch}
                            selected={selected}
                            expandedShows={expandedShows}
                            expandedSeasons={expandedSeasons}
                            toggleShow={toggleShow}
                            toggleSeason={toggleSeason}
                            selectNode={selectNode}
                        />
                    }
                    detailPane={
                        <BundleDetailPane
                            detail={detail}
                            selected={selected}
                            isMobile={isMobile}
                            selectNode={selectNode}
                            bundleTrees={bundleTrees}
                            staleByBundle={staleByBundle}
                            selectedPaths={selectedPaths}
                            setSelectedPaths={setSelectedPaths}
                            toggleSelect={toggleSelect}
                            setPreviewTarget={setPreviewTarget}
                            bulkBusy={bulkBusy}
                            setConfirmBulkDelete={setConfirmBulkDelete}
                            setConfirmMakeActive={setConfirmMakeActive}
                        />
                    }
                />
            )}

            {/* Kometa asset lists: read apart from the Plex scan, so they show without it. */}
            <StaleDuplicatesList items={staleListed} plexShown={plexShown} />

            <OrphanedAssetsList
                orphans={orphans}
                enqueuing={isEnqueuing}
                busy={orphanDeleteBusy}
                onDelete={setConfirmOrphanDelete}
            />

            <VariantPreviewModal
                target={previewTarget}
                onClose={() => setPreviewTarget(null)}
                onDelete={handleDeleteVariant}
                onSetActive={handleSetActiveRequest}
            />
            <SetActiveConfirm
                confirmSetActive={confirmSetActive}
                setConfirmSetActive={setConfirmSetActive}
                handleSetActive={handleSetActive}
            />
            <RunConfirm
                confirmRemove={confirmRemove}
                setConfirmRemove={setConfirmRemove}
                mode={mode}
                executeCleanup={executeCleanup}
                cleanBloat={cleanBloat}
                cleanStale={cleanStale}
                cleanOrphan={cleanOrphan}
                cleanOverlaysOnly={cleanOverlaysOnly}
                selectedPaths={selectedPaths}
            />
            <BulkDeleteConfirm
                confirmBulkDelete={confirmBulkDelete}
                setConfirmBulkDelete={setConfirmBulkDelete}
                selectedPaths={selectedPaths}
                deleteSelected={deleteSelected}
            />
            <OrphanDeleteConfirm
                confirmOrphanDelete={confirmOrphanDelete}
                setConfirmOrphanDelete={setConfirmOrphanDelete}
                deleteAllOrphans={deleteAllOrphans}
                deleteOrphan={deleteOrphan}
            />
            <MakeActiveConfirm
                confirmMakeActive={confirmMakeActive}
                setConfirmMakeActive={setConfirmMakeActive}
                detail={detail}
                makeActiveAndDeleteRest={makeActiveAndDeleteRest}
            />
            <LiveLogModal jobId={liveJobId} onClose={() => setLiveJobId(null)} />
        </div>
    );
};

export default PosterCleanarrPage;
