import React, { useState, useMemo } from 'react';
import { Link } from 'react-router';
import { useApiData, useApiMutation } from '../../hooks/useApiData.js';
import { useToast } from '../../contexts/ToastContext.jsx';
import { postersAPI } from '../../utils/api/posters.js';
import { Button, LoadingButton, SegmentedControl, StatusDot } from '../../components/ui/index.js';
import Spinner from '../../components/ui/Spinner.jsx';
import { PageHeader } from '../../components/ui/PageHeader';
import { useModuleEvents } from '../../hooks/useModuleEvents.js';
import { formatDate } from '../../utils/datetime.js';
import { keyedByValue } from '../../utils/keyedByValue.js';
import { lastSyncedMs, latestSyncMs } from './gdriveSync.js';

const SORT_OPTIONS = [
    { value: 'name', label: 'Name' },
    { value: 'last_synced', label: 'Last synced' },
    { value: 'size', label: 'Size' },
];

const FILTER_OPTIONS = [
    { value: 'all', label: 'All' },
    { value: 'stale', label: 'Stale (>7 days)' },
    { value: 'unrecorded', label: 'No sync recorded' },
];

const STALE_DAYS = 7;
const STALE_MS = STALE_DAYS * 24 * 60 * 60 * 1000;

const formatSize = bytes => {
    if (!bytes || bytes <= 0) return null;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    if (bytes < 1024 * 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
    return `${(bytes / 1024 / 1024 / 1024).toFixed(2)} GB`;
};

const formatLastSynced = ms => (ms == null ? 'Not recorded' : formatDate(ms));

const PosterGDriveSearchPage = () => {
    const toast = useToast();
    const [syncingFolders, setSyncingFolders] = useState(() => new Set());
    const [pickerSelection, setPickerSelection] = useState('');
    const [sortBy, setSortBy] = useState('name');
    const [filterBy, setFilterBy] = useState('all');
    // Frozen at mount so the staleness threshold is stable across re-renders.
    const [now] = useState(() => Date.now());

    const {
        data,
        isLoading: isFetching,
        error,
        refresh,
    } = useApiData({
        // A signal gives each read its own request: a refresh never joins one sent before the sync ended.
        apiFunction: () =>
            postersAPI.searchGoogleDrive({}, { signal: new AbortController().signal }),
        options: { showErrorToast: false },
    });
    const isLoading = isFetching && !data;

    // Any module's run: Poster Renamerr and Asset Renamerr can sync the drives too.
    useModuleEvents({ onStatusChange: ({ status }) => status !== 'running' && refresh() });

    const sources = useMemo(() => data?.data?.sources || [], [data]);

    const { execute: syncAll, isLoading: isSyncingAll } = useApiMutation(
        () => postersAPI.syncGDriveFolders(sources.map(s => s.name)),
        {
            showSuccessToast: false,
            onSuccess: result => {
                toast.success(result?.message || 'GDrive sync queued');
                refresh();
            },
        }
    );

    const syncOne = async folderName => {
        if (!folderName) return;
        setSyncingFolders(prev => new Set([...prev, folderName]));
        try {
            const result = await postersAPI.syncGDriveFolders([folderName]);
            toast.success(result?.message || `GDrive sync queued for "${folderName}"`);
            refresh();
        } catch (err) {
            toast.error(err?.message || `Failed to queue a sync for "${folderName}"`);
        } finally {
            setSyncingFolders(prev => {
                const next = new Set(prev);
                next.delete(folderName);
                return next;
            });
        }
    };

    const displayedSources = useMemo(() => {
        const enriched = sources.map(s => ({
            ...s,
            _lastSyncedMs: lastSyncedMs(s),
        }));

        const filtered = enriched.filter(s => {
            if (filterBy === 'unrecorded') return s._lastSyncedMs == null;
            if (filterBy === 'stale') {
                return s._lastSyncedMs != null && now - s._lastSyncedMs > STALE_MS;
            }
            return true;
        });

        const sorted = [...filtered].sort((a, b) => {
            if (sortBy === 'size') return (b.size_bytes || 0) - (a.size_bytes || 0);
            if (sortBy === 'last_synced') {
                // Most-recent first; a source without a recorded sync sinks to the bottom.
                const av = a._lastSyncedMs ?? -Infinity;
                const bv = b._lastSyncedMs ?? -Infinity;
                return bv - av;
            }
            return (a.name || '').localeCompare(b.name || '');
        });

        return sorted;
    }, [sources, filterBy, sortBy, now]);

    const sourceRows = keyedByValue(displayedSources, s => s.id || s.name);

    const totalFiles = useMemo(
        () => sources.reduce((sum, s) => sum + (s.file_count ?? 0), 0),
        [sources]
    );
    const lastSyncLabel = useMemo(() => {
        const ms = latestSyncMs(sources);
        return ms == null ? 'no sync recorded' : `last sync ${formatDate(ms)}`;
    }, [sources]);

    return (
        <div className="flex flex-col gap-5">
            {/* Toolbar */}
            <PageHeader
                title="GDrive Sources"
                description={
                    <>
                        Google Drive folders{' '}
                        <span className="font-mono text-fg-muted">sync_gdrive</span> pulls posters
                        from via rclone.
                    </>
                }
                actions={
                    <>
                        {sources.length > 0 && (
                            <LoadingButton
                                loading={isSyncingAll}
                                loadingText="Syncing…"
                                variant="surface"
                                icon="sync"
                                onClick={() => syncAll()}
                            >
                                Sync all
                            </LoadingButton>
                        )}
                        <Button as={Link} to="/settings/modules" icon="add">
                            Add source
                        </Button>
                    </>
                }
            />

            {/* Summary banner */}
            {sources.length > 0 && (
                <div className="flex items-center gap-3 px-4 py-3 rounded-[10px] bg-success/[0.08] border border-success/25">
                    <span className="w-[30px] h-[30px] rounded-lg bg-success/15 flex items-center justify-center shrink-0">
                        <span className="material-symbols-outlined text-success text-[18px]">
                            cloud_done
                        </span>
                    </span>
                    <div className="min-w-0">
                        <div className="text-dense font-semibold text-fg">Google Drive sources</div>
                        <div className="font-mono text-meta text-fg-subtle mt-0.5">
                            {sources.length} sources · {totalFiles.toLocaleString()} posters cached
                            · {lastSyncLabel}
                        </div>
                    </div>
                </div>
            )}

            {/* Controls */}
            {sources.length > 0 && (
                <div className="flex flex-wrap items-center gap-3">
                    <SegmentedControl
                        ariaLabel="Filter sources"
                        options={FILTER_OPTIONS}
                        value={filterBy}
                        onChange={setFilterBy}
                    />
                    <div className="flex items-center h-11 rounded-[9px] bg-surface border border-border focus-within:border-primary">
                        <span className="material-symbols-outlined text-[16px] text-fg-subtle pl-3">
                            sort
                        </span>
                        <select
                            value={sortBy}
                            onChange={e => setSortBy(e.target.value)}
                            className="h-full bg-transparent border-0 outline-none text-dense text-fg-muted pl-1.5 pr-3 cursor-pointer"
                            aria-label="Sort sources"
                        >
                            {SORT_OPTIONS.map(o => (
                                <option key={o.value} value={o.value}>
                                    Sort: {o.label}
                                </option>
                            ))}
                        </select>
                    </div>

                    {/* Quick-sync a specific folder */}
                    <div className="flex items-center gap-2 ml-auto">
                        <select
                            value={pickerSelection}
                            onChange={e => setPickerSelection(e.target.value)}
                            className="h-11 min-w-[180px] rounded-[9px] bg-surface border border-border text-dense text-fg-muted px-3 cursor-pointer outline-none focus:border-primary"
                            aria-label="Sync a specific folder"
                        >
                            <option value="">Sync folder…</option>
                            {[...sources]
                                .sort((a, b) => (a.name || '').localeCompare(b.name || ''))
                                .map(s => (
                                    <option key={s.name} value={s.name}>
                                        {s.name}
                                    </option>
                                ))}
                        </select>
                        <LoadingButton
                            loading={pickerSelection ? syncingFolders.has(pickerSelection) : false}
                            loadingText="Syncing…"
                            variant="surface"
                            size="small"
                            icon="sync"
                            disabled={!pickerSelection}
                            onClick={() => syncOne(pickerSelection)}
                        >
                            Sync
                        </LoadingButton>
                    </div>
                </div>
            )}

            {isLoading && <Spinner size="large" text="Loading GDrive sources..." center />}

            {!isLoading && error && (
                <p role="alert" className="text-center py-3 text-fg-subtle">
                    {data
                        ? 'The GDrive sources could not be refreshed. This list may be out of date.'
                        : 'The GDrive sources could not be loaded.'}
                </p>
            )}

            {data && sources.length === 0 && (
                <div className="text-center py-16 text-fg-subtle">
                    <span className="material-symbols-outlined text-5xl mb-4 block opacity-40">
                        cloud_off
                    </span>
                    <p className="text-lg">No GDrive sources configured</p>
                    <p className="text-sm mt-2">
                        Add a Google Drive folder in module settings to see it here.
                    </p>
                </div>
            )}

            {!isLoading && sources.length > 0 && displayedSources.length === 0 && (
                <div className="text-center py-16 text-fg-subtle">
                    <span className="material-symbols-outlined text-5xl mb-4 block opacity-40">
                        filter_alt_off
                    </span>
                    <p className="text-lg">No folders match the current filter</p>
                </div>
            )}

            {/* Sources table */}
            {!isLoading && displayedSources.length > 0 && (
                <section
                    className="bg-surface border border-border rounded-xl overflow-hidden"
                    style={{ boxShadow: '0 2px 16px -8px rgba(0,0,0,.6)' }}
                >
                    <div className="overflow-x-auto">
                        <div className="min-w-[720px]">
                            <div className="grid grid-cols-[1.4fr_1.4fr_0.8fr_1fr_0.9fr_80px] gap-3.5 px-[18px] py-2.5 border-b border-border eyebrow">
                                <span>SOURCE</span>
                                <span>DRIVE FOLDER</span>
                                <span>POSTERS</span>
                                <span>LAST SYNC</span>
                                <span>STATUS</span>
                                <span className="text-right">ACTION</span>
                            </div>
                            {sourceRows.map(({ key, item: source }) => {
                                const syncing = syncingFolders.has(source.name) || isSyncingAll;
                                const st = syncing
                                    ? { label: 'Syncing', dot: 'running', tone: 'text-accent' }
                                    : source._lastSyncedMs
                                      ? { label: 'Synced', dot: 'success', tone: 'text-success' }
                                      : { label: 'No record', dot: 'idle', tone: 'text-fg-subtle' };
                                return (
                                    <div
                                        key={key}
                                        className="grid grid-cols-[1.4fr_1.4fr_0.8fr_1fr_0.9fr_80px] gap-3.5 items-center px-[18px] py-3 border-b border-border-light hover:bg-row-hover transition-colors"
                                    >
                                        <div className="flex items-center gap-2.5 min-w-0">
                                            <span className="w-[30px] h-[30px] rounded-lg bg-accent/12 flex items-center justify-center shrink-0">
                                                <span className="material-symbols-outlined text-accent text-[16px]">
                                                    folder
                                                </span>
                                            </span>
                                            <span className="font-semibold text-sm text-fg truncate">
                                                {source.name}
                                            </span>
                                        </div>
                                        <span
                                            className="font-mono text-meta text-fg-data truncate"
                                            title={source.location}
                                        >
                                            {source.location}
                                        </span>
                                        <span
                                            className="font-mono text-xs text-fg-muted"
                                            title={
                                                source.size_bytes > 0
                                                    ? formatSize(source.size_bytes)
                                                    : undefined
                                            }
                                        >
                                            {(source.file_count ?? 0).toLocaleString()}
                                        </span>
                                        <span className="font-mono text-meta text-fg-subtle truncate">
                                            {formatLastSynced(source._lastSyncedMs)}
                                        </span>
                                        <span
                                            className={`flex items-center gap-1.5 text-xs font-semibold ${st.tone}`}
                                        >
                                            <StatusDot status={st.dot} size={6} ring={false} />
                                            {st.label}
                                        </span>
                                        <div className="flex justify-end">
                                            <LoadingButton
                                                loading={syncingFolders.has(source.name)}
                                                loadingText=""
                                                variant="ghost"
                                                size="small"
                                                icon="sync"
                                                aria-label={`Sync ${source.name}`}
                                                onClick={() => syncOne(source.name)}
                                            />
                                        </div>
                                    </div>
                                );
                            })}
                        </div>
                    </div>
                </section>
            )}
        </div>
    );
};

export default PosterGDriveSearchPage;
