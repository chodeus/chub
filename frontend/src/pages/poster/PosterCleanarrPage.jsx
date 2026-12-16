import React, { useState, useMemo, useCallback } from 'react';
import { Link } from 'react-router';
import { useStreamToken } from '../../hooks/useStreamToken.js';
import { useIsMobile } from '../../hooks/useIsMobile.js';
import { useToast } from '../../contexts/ToastContext.jsx';
import { postersAPI } from '../../utils/api/posters.js';
import { Modal } from '../../components/modals/Modal';
import { Button, LoadingButton } from '../../components/ui/index.js';
import { PageHeader } from '../../components/ui/PageHeader';
import Spinner from '../../components/ui/Spinner.jsx';
import CleanarrModeBar, { MODE_META } from './CleanarrModeBar.jsx';
import { formatBytes } from '../../utils/tools.js';
import { attributeStale, detailFor, detailCounts } from './bundleTree.js';
import { VARIANT_DELETE_ERRORS, deleteVariants, variantDeleteSummary } from './cleanarrRequests.js';
import VariantTile from './VariantTile.jsx';
import BundleTreeRow from './BundleTreeRow.jsx';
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

    // ---- Tab filtering ----
    const filteredBundles = useMemo(() => {
        return bundles.filter(b => {
            if (tab !== 'all' && b.metadata_type_label !== tab) return false;
            if (search && !(b.title || '').toLowerCase().includes(search.toLowerCase()))
                return false;
            return true;
        });
    }, [bundles, tab, search]);

    const detail = useMemo(
        () => detailFor(selected, bundles, bundleTrees),
        [selected, bundles, bundleTrees]
    );

    const selectAllBloat = () => {
        if (!detail) return;
        const next = new Set(selectedPaths);
        for (const v of detail.variants) {
            if (!v.active && (v.cls?.source || 'uploads') !== 'plex') next.add(v.path);
        }
        setSelectedPaths(next);
    };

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
    // A Plex scan in hand: the stale items it matches show on their bundles instead.
    const plexShown = hasScanned && !byMedia.error && !plexBusyEmpty && !scanMissing;
    const staleListed = plexShown ? unmatchedStale : staleItems;
    const overlaysNote = cleanOverlaysOnly ? ' (Kometa overlays only)' : '';
    const picked = selectedPaths.size;
    const removeTargets = [
        cleanBloat &&
            (picked > 0
                ? `${picked} selected variant${picked === 1 ? '' : 's'}${overlaysNote}`
                : `every bloat variant across your entire library${overlaysNote}`),
        cleanStale && 'every stale duplicate whose current copy is on disk',
        cleanOrphan && 'every orphaned asset',
    ].filter(Boolean);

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
            .filter(v => v.path !== keepPath && (v.cls?.source || 'uploads') !== 'plex')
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

    // ---- Render ----
    const {
        bloatInDetail,
        plexInDetail,
        activeInDetail,
        staleInDetail,
        reclaimableBytes,
        subtreeBloat,
    } = detailCounts(detail, selected, bundleTrees, staleByBundle);

    return (
        <div className="flex flex-col gap-4">
            {/* Toolbar — title + mono summary stats + legend */}
            <PageHeader
                title="Poster Cleanarr"
                description={
                    hasScanned && stats ? (
                        <span className="inline-flex flex-wrap items-center gap-x-2.5 gap-y-1">
                            <span className="font-mono text-dense text-fg-muted">
                                {stats.bundle_count} items
                            </span>
                            <span className="text-fg-dim">·</span>
                            <span className="font-mono text-dense text-fg-muted">
                                {stats.variant_count} variants
                            </span>
                            <span className="text-fg-dim">·</span>
                            <span className="font-mono text-dense text-error">
                                {stats.bloat_count} bloat
                            </span>
                            <span className="text-fg-dim">·</span>
                            <span className="font-mono text-dense text-success">
                                {formatBytes(stats.bloat_size)} reclaimable
                            </span>
                            {staleItems.length > 0 && (
                                <>
                                    <span className="text-fg-dim">·</span>
                                    <span className="font-mono text-dense text-warning">
                                        {staleItems.length} stale duplicate
                                        {staleItems.length === 1 ? '' : 's'}
                                    </span>
                                </>
                            )}
                        </span>
                    ) : (
                        'Review Plex poster variants and clean up unused (bloat) images.'
                    )
                }
                actions={
                    hasScanned &&
                    stats && (
                        <span className="flex items-center gap-3.5 font-mono text-meta text-fg-subtle">
                            <span className="flex items-center gap-1.5">
                                <span className="w-2 h-2 rounded-full bg-error" />
                                bloat
                            </span>
                            <span className="flex items-center gap-1.5">
                                <span className="w-2 h-2 rounded-full bg-warning" />
                                stale duplicate
                            </span>
                        </span>
                    )
                }
            />

            {/* Transcoder + extra notes */}
            {hasScanned && stats && (
                <div className="flex flex-col gap-1 text-xs text-fg-subtle -mt-1">
                    {transcoder && transcoder.count > 0 && (
                        <div>
                            PhotoTranscoder cache:{' '}
                            <span className="font-mono text-fg-muted">
                                {transcoder.count.toLocaleString()} files ·{' '}
                                {formatBytes(transcoder.size_bytes)}
                            </span>{' '}
                            reclaimable ·{' '}
                            <Link to="/settings/modules" className="text-accent hover:underline">
                                Clean from Plex Maintenance →
                            </Link>
                        </div>
                    )}
                    {plexShown && unmatchedStale.length > 0 && (
                        <div>
                            {unmatchedStale.length} stale not matched to a Plex item (see below)
                        </div>
                    )}
                    {orphans.length > 0 && <div>orphaned assets: {orphans.length} (see below)</div>}
                </div>
            )}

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
                    ) : (
                        'No poster variants found. Plex metadata looks clean.'
                    )}
                </div>
            ) : (
                <>
                    {/* ---- Master-detail split ---- */}
                    {/* On mobile we collapse to a single column and toggle which pane
                    is visible based on selection; on desktop both panes render
                    side-by-side as before. Internal scroll containers are still
                    present on mobile but become no-ops because the grid has no
                    minHeight there — the page scrolls naturally instead. */}
                    <section
                        className="rounded-xl border border-border overflow-hidden bg-surface"
                        style={{ boxShadow: '0 2px 16px -8px rgba(0,0,0,.6)' }}
                    >
                        <div
                            className="grid"
                            style={{
                                gridTemplateColumns: isMobile ? '1fr' : '560px 1fr',
                                // Cap the panel near the viewport so a long media
                                // list scrolls inside its own pane instead of the
                                // whole page growing to fit it. The report header
                                // above can still scroll away. The single
                                // minmax(0, 1fr) row is what actually constrains the
                                // columns to that height — a bare max-height would
                                // just clip the list instead of letting it scroll.
                                gridTemplateRows: isMobile ? undefined : 'minmax(0, 1fr)',
                                maxHeight: isMobile ? undefined : 'calc(100vh - 150px)',
                            }}
                        >
                            {/* Left pane — hidden on mobile when a node is selected */}
                            {(!isMobile || !selected) && (
                                <div
                                    className={`flex flex-col min-h-0 overflow-hidden ${
                                        isMobile ? '' : 'border-r border-border'
                                    }`}
                                >
                                    {/* Tabs */}
                                    <div className="flex gap-1 p-2 border-b border-border">
                                        {[
                                            ['all', 'All'],
                                            ['movie', 'Movies'],
                                            ['show', 'Shows'],
                                            ['collection', 'Collections'],
                                        ].map(([v, label]) => (
                                            <button
                                                key={v}
                                                type="button"
                                                onClick={() => setTab(v)}
                                                className={`touch-expand flex-1 min-w-11 px-2 py-[7px] text-xs rounded-[7px] cursor-pointer border transition-colors ${
                                                    tab === v
                                                        ? 'bg-primary text-on-color border-transparent font-semibold'
                                                        : 'bg-transparent text-fg-muted border-transparent hover:bg-row-hover'
                                                }`}
                                            >
                                                {label}
                                            </button>
                                        ))}
                                    </div>
                                    <div className="m-2 flex items-center gap-2 h-9 px-3 rounded-lg bg-surface-inset border border-border focus-within:border-primary transition-colors">
                                        <span className="material-symbols-outlined text-[16px] text-fg-subtle">
                                            search
                                        </span>
                                        <input
                                            type="search"
                                            value={search}
                                            onChange={e => setSearch(e.target.value)}
                                            placeholder="Search titles…"
                                            className="flex-1 min-w-0 bg-transparent border-0 outline-none text-dense text-fg placeholder:text-fg-subtle"
                                        />
                                    </div>
                                    {/* Tree list */}
                                    <div className="overflow-y-auto flex-1">
                                        {filteredBundles.length === 0 ? (
                                            <div className="text-center text-fg-subtle text-sm p-4">
                                                No matches
                                            </div>
                                        ) : (
                                            filteredBundles.map(bundle => (
                                                <BundleTreeRow
                                                    key={bundle.bundle_path}
                                                    bundle={bundle}
                                                    tree={bundleTrees.get(bundle.bundle_path)}
                                                    selected={selected}
                                                    expandedShows={expandedShows}
                                                    expandedSeasons={expandedSeasons}
                                                    onToggleShow={toggleShow}
                                                    onToggleSeason={toggleSeason}
                                                    onSelect={selectNode}
                                                    staleCount={
                                                        staleByBundle.get(bundle.bundle_path) || 0
                                                    }
                                                />
                                            ))
                                        )}
                                    </div>
                                </div>
                            )}
                            {/* Right pane — on mobile, only rendered when a node is selected */}
                            {(!isMobile || selected) && (
                                <div className="flex flex-col min-w-0 min-h-0">
                                    {!detail ? (
                                        <div className="p-12 text-center text-fg-subtle">
                                            Select an item on the left. Shows have chevrons to drill
                                            into seasons and episodes.
                                        </div>
                                    ) : (
                                        <>
                                            <header className="p-4 border-b border-border">
                                                {isMobile && (
                                                    <button
                                                        type="button"
                                                        onClick={() => selectNode(null)}
                                                        className="mb-2 min-h-11 text-sm text-fg cursor-pointer inline-flex items-center gap-1 hover:underline"
                                                    >
                                                        ← Back to list
                                                    </button>
                                                )}
                                                <div className="text-xs text-fg-muted mb-1 flex items-center gap-2">
                                                    {detail.breadcrumb.map((crumb, i) => (
                                                        <React.Fragment key={crumb.key}>
                                                            {i > 0 && (
                                                                <span className="text-fg-subtle">
                                                                    ›
                                                                </span>
                                                            )}
                                                            {crumb.node ? (
                                                                <button
                                                                    type="button"
                                                                    onClick={() =>
                                                                        selectNode(crumb.node)
                                                                    }
                                                                    className="cursor-pointer hover:text-fg"
                                                                >
                                                                    {crumb.label}
                                                                </button>
                                                            ) : (
                                                                <span>{crumb.label}</span>
                                                            )}
                                                        </React.Fragment>
                                                    ))}
                                                </div>
                                                <h3 className="font-display text-lg font-semibold text-fg m-0">
                                                    {
                                                        detail.breadcrumb[
                                                            detail.breadcrumb.length - 1
                                                        ].label
                                                    }
                                                </h3>
                                                <div className="font-mono text-xs text-fg-muted mt-1.5">
                                                    {detail.variants.length} variants ·{' '}
                                                    <span className="text-success">
                                                        {activeInDetail} active
                                                    </span>{' '}
                                                    ·{' '}
                                                    <span className="text-error">
                                                        {bloatInDetail} bloat here
                                                    </span>
                                                    {staleInDetail > 0 && (
                                                        <>
                                                            {' '}
                                                            ·{' '}
                                                            <span
                                                                style={{ color: 'var(--warning)' }}
                                                            >
                                                                {staleInDetail} stale duplicate
                                                                {staleInDetail === 1 ? '' : 's'}
                                                            </span>
                                                        </>
                                                    )}
                                                    {selected?.kind === 'show' &&
                                                        subtreeBloat > bloatInDetail && (
                                                            <>
                                                                {' '}
                                                                ·{' '}
                                                                <span className="text-fg-subtle">
                                                                    {subtreeBloat} in subtree
                                                                </span>
                                                            </>
                                                        )}
                                                    {plexInDetail > 0 && (
                                                        <>
                                                            {' '}
                                                            ·{' '}
                                                            <span className="text-fg-subtle">
                                                                {plexInDetail} plex
                                                            </span>
                                                        </>
                                                    )}
                                                    {bloatInDetail > 0 && (
                                                        <>
                                                            {' '}
                                                            · {formatBytes(reclaimableBytes)}{' '}
                                                            reclaimable
                                                        </>
                                                    )}
                                                </div>
                                            </header>
                                            <div className="flex-1 overflow-y-auto p-4">
                                                {detail.variants.length === 0 ? (
                                                    <div className="text-center text-fg-subtle py-12">
                                                        No variants at this level.
                                                    </div>
                                                ) : (
                                                    <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 gap-3">
                                                        {detail.variants.map(v => (
                                                            <VariantTile
                                                                key={v.path}
                                                                variant={v}
                                                                selected={selectedPaths.has(v.path)}
                                                                onToggleSelect={toggleSelect}
                                                                onPreview={variant =>
                                                                    setPreviewTarget({
                                                                        variant,
                                                                        bundle: detail.bundle,
                                                                    })
                                                                }
                                                            />
                                                        ))}
                                                    </div>
                                                )}
                                            </div>
                                            {/* Per-item bulk action bar */}
                                            {detail.variants.length > 0 && (
                                                <div className="flex flex-wrap items-center gap-2 p-3 border-t border-border bg-surface-alt">
                                                    <span className="text-xs text-fg-muted mr-auto">
                                                        {selectedPaths.size > 0
                                                            ? `${selectedPaths.size} selected`
                                                            : `${bloatInDetail} bloat available`}
                                                    </span>
                                                    <Button
                                                        variant="ghost"
                                                        onClick={selectAllBloat}
                                                        disabled={bloatInDetail === 0}
                                                    >
                                                        Select all bloat
                                                    </Button>
                                                    <LoadingButton
                                                        loading={bulkBusy}
                                                        loadingText="Deleting…"
                                                        variant="danger"
                                                        onClick={() => setConfirmBulkDelete(true)}
                                                        disabled={selectedPaths.size === 0}
                                                    >
                                                        Delete selected
                                                    </LoadingButton>
                                                    <LoadingButton
                                                        loading={bulkBusy}
                                                        loadingText="Applying…"
                                                        variant="primary"
                                                        onClick={() => {
                                                            if (selectedPaths.size !== 1) {
                                                                toast.error(
                                                                    'Tick exactly one variant to promote'
                                                                );
                                                                return;
                                                            }
                                                            const [keepPath] = [...selectedPaths];
                                                            setConfirmMakeActive({ keepPath });
                                                        }}
                                                        // No rating_key = no Plex item to promote
                                                        // against; mirrors the preview modal gate.
                                                        disabled={
                                                            selectedPaths.size !== 1 ||
                                                            !detail.bundle.rating_key
                                                        }
                                                        title={
                                                            detail.bundle.rating_key
                                                                ? undefined
                                                                : 'Not in Plex — this bundle has no item to promote against'
                                                        }
                                                    >
                                                        Make active &amp; delete rest
                                                    </LoadingButton>
                                                </div>
                                            )}
                                        </>
                                    )}
                                </div>
                            )}
                        </div>
                    </section>
                </>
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
            <Modal isOpen={!!confirmSetActive} onClose={() => setConfirmSetActive(null)}>
                <Modal.Header>Make active in Plex?</Modal.Header>
                <Modal.Body>
                    <p className="text-sm">
                        This will set the selected variant as the active poster for{' '}
                        <strong>{confirmSetActive?.bundle?.title || 'this item'}</strong> in Plex.
                        The currently-active variant becomes bloat.
                    </p>
                </Modal.Body>
                <Modal.Footer align="right">
                    <Button variant="secondary" onClick={() => setConfirmSetActive(null)}>
                        Cancel
                    </Button>
                    <Button variant="primary" onClick={handleSetActive}>
                        Make active
                    </Button>
                </Modal.Footer>
            </Modal>
            <Modal isOpen={confirmRemove} onClose={() => setConfirmRemove(false)}>
                <Modal.Header>
                    {mode === 'clear' ? 'Clear the restore directory?' : 'Permanently delete?'}
                </Modal.Header>
                <Modal.Body>
                    {mode === 'clear' ? (
                        <p className="text-sm">
                            This will permanently delete{' '}
                            <strong>every file in the Restore directory</strong>. These were moved
                            there by previous &apos;Move&apos; runs and can currently still be
                            restored; clearing makes them unrecoverable.
                        </p>
                    ) : (
                        <div className="text-sm space-y-2">
                            <p>This will permanently delete, from disk:</p>
                            <ul className="list-disc pl-5">
                                {removeTargets.map(target => (
                                    <li key={target} className="font-semibold">
                                        {target}
                                    </li>
                                ))}
                            </ul>
                            <p>
                                This cannot be undone. Consider running <em>Move</em> instead if
                                you&apos;d like to keep a copy.
                            </p>
                        </div>
                    )}
                </Modal.Body>
                <Modal.Footer align="right">
                    <Button variant="secondary" onClick={() => setConfirmRemove(false)}>
                        Cancel
                    </Button>
                    <Button
                        variant="danger"
                        onClick={() => {
                            setConfirmRemove(false);
                            executeCleanup();
                        }}
                    >
                        {MODE_META[mode]?.action || 'Confirm'}
                    </Button>
                </Modal.Footer>
            </Modal>
            <Modal isOpen={confirmBulkDelete} onClose={() => setConfirmBulkDelete(false)}>
                <Modal.Header>
                    Delete {selectedPaths.size} selected variant
                    {selectedPaths.size === 1 ? '' : 's'}?
                </Modal.Header>
                <Modal.Body>
                    <p className="text-sm">
                        Each variant is deleted from disk immediately. This cannot be undone — use{' '}
                        <em>Move</em> mode instead if you want a restore path.
                    </p>
                </Modal.Body>
                <Modal.Footer align="right">
                    <Button variant="secondary" onClick={() => setConfirmBulkDelete(false)}>
                        Cancel
                    </Button>
                    <Button
                        variant="danger"
                        onClick={() => {
                            setConfirmBulkDelete(false);
                            deleteSelected();
                        }}
                    >
                        Delete {selectedPaths.size}
                    </Button>
                </Modal.Footer>
            </Modal>
            <Modal isOpen={!!confirmOrphanDelete} onClose={() => setConfirmOrphanDelete(null)}>
                <Modal.Header>
                    {confirmOrphanDelete?.all
                        ? 'Delete every orphaned asset?'
                        : 'Delete this orphaned asset?'}
                </Modal.Header>
                <Modal.Body>
                    <p className="text-sm">
                        {confirmOrphanDelete?.all ? (
                            <>
                                Runs the orphan cleanup now. Every Kometa asset is checked against
                                your library again, and the ones that still have no match are
                                deleted from disk. This cannot be undone.
                            </>
                        ) : (
                            <>
                                <span className="font-mono break-all">
                                    {confirmOrphanDelete?.path}
                                </span>{' '}
                                is deleted from disk. This cannot be undone.
                            </>
                        )}
                    </p>
                </Modal.Body>
                <Modal.Footer align="right">
                    <Button variant="secondary" onClick={() => setConfirmOrphanDelete(null)}>
                        Cancel
                    </Button>
                    <Button
                        variant="danger"
                        onClick={() => {
                            const target = confirmOrphanDelete;
                            setConfirmOrphanDelete(null);
                            if (target?.all) deleteAllOrphans();
                            else if (target?.path) deleteOrphan(target.path);
                        }}
                    >
                        Delete
                    </Button>
                </Modal.Footer>
            </Modal>
            <Modal isOpen={!!confirmMakeActive} onClose={() => setConfirmMakeActive(null)}>
                <Modal.Header>Promote variant and delete rest?</Modal.Header>
                <Modal.Body>
                    <p className="text-sm">
                        The ticked variant becomes the active poster in Plex for{' '}
                        <strong>{detail?.breadcrumb?.[detail.breadcrumb.length - 1]?.label}</strong>
                        , then every other non-Plex variant in this view is deleted from disk. Plex
                        defaults are left alone. This cannot be undone.
                    </p>
                </Modal.Body>
                <Modal.Footer align="right">
                    <Button variant="secondary" onClick={() => setConfirmMakeActive(null)}>
                        Cancel
                    </Button>
                    <Button variant="primary" onClick={makeActiveAndDeleteRest}>
                        Make active &amp; delete rest
                    </Button>
                </Modal.Footer>
            </Modal>
            <LiveLogModal jobId={liveJobId} onClose={() => setLiveJobId(null)} />
        </div>
    );
};

export default PosterCleanarrPage;
