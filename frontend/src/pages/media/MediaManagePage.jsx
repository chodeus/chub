import React, { useState, useMemo, useEffect, useRef } from 'react';
import { useApiData, useApiMutation } from '../../hooks/useApiData.js';
import { useToast } from '../../contexts/ToastContext.jsx';
import { useLatestRef } from '../../hooks/useLatestRef.js';
import { mediaAPI } from '../../utils/api/media.js';
import { apiCore } from '../../utils/api/core.js';
import { Modal } from '../../components/modals/Modal';
import { Button, LoadingButton } from '../../components/ui/index.js';
import { PageHeader } from '../../components/ui/PageHeader';
import Spinner from '../../components/ui/Spinner.jsx';
import { LibraryMaintenance } from '../../components/maintenance/LibraryMaintenance.jsx';
import { downloadBlob } from '../../utils/download.js';
import { POLL_UNREACHABLE, pollJobUntilDone } from '../../utils/jobPoll.js';
import { showDeleteOutcome } from '../../utils/deleteOutcome.js';
import { dupIds, dupKey, instanceNames } from './duplicateGroups.js';
import { FolderCollisions } from './FolderCollisions.jsx';
import { ManageSectionHeader } from './ManageSectionHeader.jsx';
import { ResolveDuplicatesModal } from './ResolveDuplicatesModal.jsx';
import { NestedIssues } from './NestedIssues.jsx';

const fmtBytes = n => {
    if (!n) return '0 B';
    const u = ['B', 'KB', 'MB', 'GB', 'TB'];
    let s = n;
    let i = 0;
    while (s >= 1024 && i < u.length - 1) {
        s /= 1024;
        i += 1;
    }
    return `${s.toFixed(1)} ${u[i]}`;
};

/** One duplicate group: a header that expands to the mock's per-copy grid
 *  (checkbox + quality + size + path + suggested KEEP/DUPLICATE). Copy details
 *  are loaded lazily on first expand (they need a live *arr probe per copy). */
const DuplicateGroup = ({
    dup,
    expanded,
    members,
    loading,
    selected,
    onToggleExpand,
    onToggleSelect,
    onResolve,
}) => {
    const uniqueInstances = instanceNames(dup);
    // The largest file is the suggested keeper; the rest are flagged duplicates.
    const keepId =
        members && members.length
            ? members.reduce((a, b) =>
                  (b.live?.size_bytes ?? 0) > (a.live?.size_bytes ?? 0) ? b : a
              ).id
            : null;

    return (
        <section className="bg-surface border border-border rounded-xl overflow-hidden">
            <button
                type="button"
                onClick={onToggleExpand}
                className="w-full flex items-center gap-3 px-4 py-3 text-left hover:bg-row-hover transition-colors"
            >
                <span
                    className="material-symbols-outlined text-[18px] text-fg-subtle transition-transform shrink-0"
                    style={{ transform: expanded ? 'rotate(90deg)' : 'none' }}
                    aria-hidden="true"
                >
                    chevron_right
                </span>
                <span className="font-display text-heading font-semibold text-fg truncate">
                    {dup.title || dup.normalized_title}
                </span>
                {dup.year && <span className="font-mono text-xs text-fg-subtle">{dup.year}</span>}
                <span className="font-mono text-micro uppercase px-[7px] py-0.5 rounded-[5px] bg-warning/15 text-warning shrink-0">
                    {dup.count} copies
                </span>
                {uniqueInstances.length > 0 && (
                    <span className="ml-auto font-mono text-meta text-fg-subtle truncate hidden sm:inline">
                        {uniqueInstances.join(' · ')}
                    </span>
                )}
            </button>

            {expanded &&
                (loading ? (
                    <div className="px-4 py-4 border-t border-border-light text-sm">
                        <Spinner size="small" text="Probing copies…" />
                    </div>
                ) : members && members.length ? (
                    <div className="border-t border-border-light">
                        {/* Fixed 26px/96px tracks plus three fr columns collapse to
                            ellipsis below ~560px — scroll the rows instead. */}
                        <div className="overflow-x-auto">
                            <div className="min-w-[560px]">
                                {members.map(m => {
                                    const id = m.id;
                                    const live = m.live || {};
                                    const isKeep = id === keepId;
                                    const isSel = selected.has(id);
                                    return (
                                        <div
                                            key={id}
                                            className="grid items-center gap-3 px-4 py-3 border-b border-border-light last:border-0"
                                            style={{
                                                gridTemplateColumns: '26px 1.2fr 0.7fr 1.7fr 96px',
                                            }}
                                        >
                                            <button
                                                type="button"
                                                onClick={() =>
                                                    onToggleSelect(id, live.size_bytes ?? 0)
                                                }
                                                aria-label={isSel ? 'Deselect copy' : 'Select copy'}
                                                className="touch-expand w-[18px] h-[18px] rounded-[5px] flex items-center justify-center transition-colors"
                                                style={{
                                                    background: isSel
                                                        ? 'var(--primary)'
                                                        : 'transparent',
                                                    border: `1px solid ${isSel ? 'var(--primary)' : 'var(--border-strong)'}`,
                                                }}
                                            >
                                                {isSel && (
                                                    <span className="material-symbols-outlined text-on-color text-[13px]">
                                                        check
                                                    </span>
                                                )}
                                            </button>
                                            <span
                                                className={`font-mono text-dense font-semibold truncate ${
                                                    isKeep ? 'text-success' : 'text-fg-muted'
                                                }`}
                                                title={live.quality || ''}
                                            >
                                                {live.quality || '—'}
                                            </span>
                                            <span className="font-mono text-xs text-fg-muted">
                                                {live.size_human || '—'}
                                            </span>
                                            <span
                                                className="font-mono text-meta text-fg-subtle truncate"
                                                title={live.path || m.folder || ''}
                                            >
                                                {live.path || m.folder || '—'}
                                            </span>
                                            <span className="text-right">
                                                <span
                                                    className={`font-mono text-micro font-semibold px-[9px] py-[3px] rounded-full ${
                                                        isKeep
                                                            ? 'bg-success/15 text-success'
                                                            : 'bg-error/15 text-error'
                                                    }`}
                                                >
                                                    {isKeep ? 'KEEP' : 'DUPLICATE'}
                                                </span>
                                            </span>
                                        </div>
                                    );
                                })}
                            </div>
                        </div>
                        <div className="flex justify-end px-4 py-2.5">
                            <Button
                                variant="ghost"
                                size="small"
                                icon="auto_fix_high"
                                disabled={!onResolve}
                                title={
                                    onResolve ? undefined : 'Wait for the cache refresh to finish'
                                }
                                onClick={() => onResolve(dup)}
                            >
                                Resolve manually
                            </Button>
                        </div>
                    </div>
                ) : (
                    <div className="px-4 py-4 border-t border-border-light text-sm text-fg-subtle">
                        Couldn&apos;t load copy details for this group.
                    </div>
                ))}
        </section>
    );
};

/** The Duplicates section: lazy-expand per-group copy grids, a cross-group
 *  selection, and a bulk-delete bar. Falls back to the per-group Resolve modal
 *  for picking a keeper manually. */
const DuplicatesSection = ({ duplicates, onResolve, onRefresh }) => {
    const toast = useToast();
    const [expanded, setExpanded] = useState({});
    const [membersByKey, setMembersByKey] = useState({});
    const [loadingKeys, setLoadingKeys] = useState(() => new Set());
    // id -> size_bytes, so the bulk bar can total the space freed.
    const [selected, setSelected] = useState({});
    // Off by default; disk deletion is opt-in and confirmed in the modal.
    const [deleteFiles, setDeleteFiles] = useState(false);
    const [confirmOpen, setConfirmOpen] = useState(false);
    const [busy, setBusy] = useState(false);
    const [filter, setFilter] = useState('');
    const listRef = useLatestRef(duplicates);
    // A reloaded list can keep a group's key with different copies: drop what was loaded for it
    const [shownDuplicates, setShownDuplicates] = useState(duplicates);
    if (shownDuplicates !== duplicates) {
        setShownDuplicates(duplicates);
        setMembersByKey({});
        setExpanded({});
        setSelected({});
    }

    const toggleExpand = async dup => {
        const k = dupKey(dup);
        const willOpen = !expanded[k];
        setExpanded(e => ({ ...e, [k]: willOpen }));
        if (willOpen && !membersByKey[k]) {
            const list = duplicates;
            setLoadingKeys(s => new Set(s).add(k));
            try {
                const res = await mediaAPI.fetchDuplicateMembers(dupIds(dup));
                // A reload since the request started: these copies may be out of date
                if (listRef.current === list) {
                    setMembersByKey(m => ({ ...m, [k]: res?.data?.members || [] }));
                }
            } catch {
                if (listRef.current === list) setMembersByKey(m => ({ ...m, [k]: [] }));
            } finally {
                setLoadingKeys(s => {
                    const n = new Set(s);
                    n.delete(k);
                    return n;
                });
            }
        }
    };

    const toggleSelect = (id, bytes) =>
        setSelected(sel => {
            const next = { ...sel };
            if (id in next) delete next[id];
            else next[id] = bytes;
            return next;
        });

    const selectedIds = Object.keys(selected).map(Number);
    const freed = selectedIds.reduce((sum, id) => sum + (selected[id] || 0), 0);

    const doDelete = async () => {
        setConfirmOpen(false);
        setBusy(true);
        try {
            const res = await mediaAPI.bulkDeleteMedia(selectedIds, { deleteFiles });
            const removed = res?.data?.removed?.length ?? selectedIds.length;
            showDeleteOutcome(
                toast,
                res?.data,
                `Deleted ${removed} cop${removed === 1 ? 'y' : 'ies'}`
            );
            setSelected({});
            setMembersByKey({});
            setExpanded({});
            onRefresh();
        } catch {
            toast.error('Bulk delete failed');
        } finally {
            setBusy(false);
        }
    };

    const q = filter.trim().toLowerCase();
    const shown = q
        ? duplicates.filter(d => (d.title || d.normalized_title || '').toLowerCase().includes(q))
        : duplicates;

    return (
        <section className="mt-6">
            <ManageSectionHeader
                icon="content_copy"
                iconClass="text-accent"
                title="Duplicate Files"
                count={`${duplicates.length} group${duplicates.length === 1 ? '' : 's'}`}
                countClass="bg-warning/15 text-warning"
            >
                {duplicates.length > 0 && (
                    <div className="ml-auto flex items-center gap-2 h-9 px-3 rounded-lg bg-surface border border-border focus-within:border-primary w-full sm:w-auto sm:flex-[0_1_280px]">
                        <span
                            className="material-symbols-outlined text-base text-fg-subtle"
                            aria-hidden="true"
                        >
                            search
                        </span>
                        <input
                            type="text"
                            value={filter}
                            onChange={e => setFilter(e.target.value)}
                            placeholder="Filter duplicates…"
                            className="flex-1 min-w-0 bg-transparent border-0 outline-none text-dense text-fg placeholder:text-fg-subtle"
                        />
                    </div>
                )}
            </ManageSectionHeader>

            {duplicates.length === 0 && (
                <div className="rounded-xl bg-surface border border-border px-4 py-6 text-center text-sm text-fg-subtle">
                    No duplicate files found.
                </div>
            )}

            {selectedIds.length > 0 && (
                <div className="flex items-center gap-3.5 flex-wrap px-4 py-3 mb-4 rounded-lg bg-primary/10 border border-primary/30">
                    <span className="flex items-center justify-center w-5 h-5 rounded-[5px] bg-primary">
                        <span className="material-symbols-outlined text-on-color text-[14px]">
                            check
                        </span>
                    </span>
                    <span className="text-dense font-semibold text-fg">
                        {selectedIds.length} cop{selectedIds.length === 1 ? 'y' : 'ies'} selected
                    </span>
                    <span className="font-mono text-xs text-fg-muted">frees {fmtBytes(freed)}</span>
                    <div className="ml-auto flex gap-2">
                        <Button variant="ghost" size="small" onClick={() => setSelected({})}>
                            Clear
                        </Button>
                        <LoadingButton
                            loading={busy}
                            loadingText="Deleting…"
                            variant="danger"
                            size="small"
                            icon="delete"
                            onClick={() => setConfirmOpen(true)}
                        >
                            Delete copies
                        </LoadingButton>
                    </div>
                </div>
            )}

            <div className="flex flex-col gap-3.5">
                {shown.slice(0, 10).map(dup => {
                    const k = dupKey(dup);
                    return (
                        <DuplicateGroup
                            key={k}
                            dup={dup}
                            expanded={!!expanded[k]}
                            members={membersByKey[k]}
                            loading={loadingKeys.has(k)}
                            selected={new Set(selectedIds)}
                            onToggleExpand={() => toggleExpand(dup)}
                            onToggleSelect={toggleSelect}
                            onResolve={onResolve}
                        />
                    );
                })}
            </div>

            <Modal isOpen={confirmOpen} onClose={() => setConfirmOpen(false)} size="small">
                <Modal.Header>Delete Duplicate Copies</Modal.Header>
                <Modal.Body>
                    <p className="text-fg-muted">
                        Delete{' '}
                        <span className="font-semibold text-fg">
                            {selectedIds.length} cop{selectedIds.length === 1 ? 'y' : 'ies'}
                        </span>
                        ? This action cannot be undone.
                    </p>
                    <label className="touch-expand flex items-center gap-2 mt-3 cursor-pointer">
                        <input
                            type="checkbox"
                            checked={deleteFiles}
                            onChange={e => setDeleteFiles(e.target.checked)}
                            className="rounded border-border"
                        />
                        <span className="text-sm text-fg-muted">Also delete files from disk</span>
                    </label>
                    {deleteFiles && (
                        <p className="text-xs text-warning mt-1">
                            Warning: This will permanently remove the media files from your ARR
                            instance and disk.
                        </p>
                    )}
                </Modal.Body>
                <Modal.Footer align="right">
                    <Button variant="ghost" onClick={() => setConfirmOpen(false)}>
                        Cancel
                    </Button>
                    <LoadingButton
                        loading={busy}
                        loadingText="Deleting…"
                        variant="danger"
                        icon="delete"
                        onClick={doDelete}
                    >
                        Delete copies
                    </LoadingButton>
                </Modal.Footer>
            </Modal>
        </section>
    );
};

const MediaManagePage = () => {
    const toast = useToast();
    const [resolveTarget, setResolveTarget] = useState(null);

    const { data: dupData, refresh: refreshDups } = useApiData({
        apiFunction: mediaAPI.fetchDuplicates,
        options: { showErrorToast: false },
    });

    const { execute: runExport, isLoading: isExporting } = useApiMutation(() =>
        mediaAPI.exportMedia({ format: 'json' })
    );

    const { data: collectionsData } = useApiData({
        apiFunction: mediaAPI.fetchCollections,
        options: { showErrorToast: false },
    });

    const duplicates = useMemo(() => dupData?.data?.duplicates || [], [dupData]);
    const folderCollisions = useMemo(() => dupData?.data?.folder_collisions || [], [dupData]);
    const collections = useMemo(
        () => collectionsData?.data?.collections || collectionsData?.data || [],
        [collectionsData]
    );

    const [isRefreshing, setIsRefreshing] = useState(false);
    const refreshRunRef = useRef(null);
    useEffect(
        () => () => {
            if (refreshRunRef.current) refreshRunRef.current.cancelled = true;
        },
        []
    );

    // Reload only once the job ends: a reload at enqueue re-caches the old list for 10 min.
    const handleRefreshCache = async () => {
        if (refreshRunRef.current) refreshRunRef.current.cancelled = true;
        const token = { cancelled: false };
        refreshRunRef.current = token;
        setIsRefreshing(true);
        try {
            const res = await mediaAPI.refreshLibrary();
            const jobId = res?.data?.job_id;
            if (!jobId) throw new Error('Cache refresh was not queued');
            const status = await pollJobUntilDone(jobId, token);
            if (token.cancelled) return;
            apiCore.clearCache('/media');
            // Stay "refreshing" until the new list is in, so Resolve can't open on the old one
            await refreshDups();
            if (token.cancelled) return;
            if (status === 'success') toast.success('Cache refreshed');
            else if (status === POLL_UNREACHABLE)
                toast.error('Lost track of the cache refresh job; the list may be out of date');
            else toast.error(`Cache refresh ended: ${status}`);
        } catch {
            if (!token.cancelled) toast.error('Cache refresh failed');
        } finally {
            if (!token.cancelled) setIsRefreshing(false);
        }
    };

    const handleExport = async () => {
        try {
            const result = await runExport();
            const items = result?.data?.data ?? [];
            const blob = new Blob([JSON.stringify(items, null, 2)], {
                type: 'application/json',
            });
            downloadBlob(blob, `chub-media-${new Date().toISOString().slice(0, 10)}.json`);
            toast.success(`Exported ${items.length} media items`);
        } catch {
            toast.error('Export failed');
        }
    };

    return (
        <div className="flex flex-col gap-5">
            <PageHeader
                title="Manage"
                description="Resolve duplicates, flag issues, and batch-import to your *arr instances."
                actions={
                    <>
                        <LoadingButton
                            loading={isRefreshing}
                            loadingText="Refreshing..."
                            variant="surface"
                            icon="refresh"
                            onClick={handleRefreshCache}
                            title="Re-sync all media from your Radarr and Sonarr instances into the local cache"
                        >
                            Refresh cache
                        </LoadingButton>
                        <LoadingButton
                            loading={isExporting}
                            loadingText="Exporting..."
                            variant="surface"
                            icon="download"
                            onClick={handleExport}
                            title="Download your media library data as a JSON file"
                        >
                            Export
                        </LoadingButton>
                    </>
                }
            />

            <DuplicatesSection
                duplicates={duplicates}
                // No resolving mid-refresh: the reload would leave the modal on old copies
                onResolve={isRefreshing ? null : setResolveTarget}
                onRefresh={refreshDups}
            />

            <FolderCollisions
                collisions={folderCollisions}
                onResolve={isRefreshing ? null : setResolveTarget}
            />

            <NestedIssues />

            {/* Collections */}
            {Array.isArray(collections) && collections.length > 0 && (
                <section className="mt-9">
                    <ManageSectionHeader
                        icon="collections_bookmark"
                        iconClass="text-primary"
                        title="Collections"
                        count={`${collections.length}`}
                        countClass="bg-primary/15 text-primary-hover"
                    />
                    <p className="text-sm text-fg-muted mb-3">
                        Your Plex collections as of the last sync. Create, rename or delete them in
                        Plex.
                    </p>
                    <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3">
                        {collections.map(col => (
                            <div
                                key={col.id}
                                className="p-3 rounded-lg bg-surface border border-border flex items-center gap-2"
                            >
                                <div className="flex items-center gap-2 min-w-0">
                                    <span className="font-medium text-fg truncate">
                                        {col.title || col.name}
                                    </span>
                                    {col.year && (
                                        <span className="text-fg-muted flex-shrink-0">
                                            ({col.year})
                                        </span>
                                    )}
                                </div>
                            </div>
                        ))}
                    </div>
                </section>
            )}

            <LibraryMaintenance />

            {resolveTarget && (
                <ResolveDuplicatesModal
                    key={dupKey(resolveTarget)}
                    target={resolveTarget}
                    onClose={() => setResolveTarget(null)}
                    onResolved={() => {
                        setResolveTarget(null);
                        refreshDups();
                    }}
                />
            )}
        </div>
    );
};

export default MediaManagePage;
