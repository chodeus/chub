import React, { useState, useCallback, useMemo, useEffect } from 'react';
import { useSearch, SEARCH_TYPES } from '../../contexts/SearchCoordinatorContext.jsx';
import { useApiMutation } from '../../hooks/useApiData.js';
import { useStreamToken } from '../../hooks/useStreamToken.js';
import { mediaAPI } from '../../utils/api/media.js';
import { Modal } from '../../components/modals/Modal';
import { Button, Pagination, SegmentedControl } from '../../components/ui/index.js';
import { PageHeader } from '../../components/ui/PageHeader';
import Spinner from '../../components/ui/Spinner.jsx';
import RecentQueries, { useRecentQueries } from '../../components/RecentQueries.jsx';
import { MediaResultCard } from './MediaResultCard.jsx';

const FILTER_STORAGE_KEY = 'chub_media_search_filters';

function loadSavedFilters() {
    try {
        const saved = localStorage.getItem(FILTER_STORAGE_KEY);
        if (saved) return JSON.parse(saved);
    } catch {
        /* ignore */
    }
    return null;
}

function saveFilters(filters) {
    try {
        localStorage.setItem(FILTER_STORAGE_KEY, JSON.stringify(filters));
    } catch {
        /* ignore */
    }
}

const TYPE_OPTIONS = [
    { value: 'all', label: 'All' },
    { value: 'movie', label: 'Movies' },
    { value: 'show', label: 'Shows' },
    { value: 'artist', label: 'Artists' },
    { value: 'album', label: 'Albums' },
];

const MediaSearchPage = () => {
    useStreamToken(); // re-render thumbnails once the stream token is ready

    const saved = useMemo(() => loadSavedFilters(), []);
    const [filters, setFilters] = useState({
        type: saved?.type || 'all',
        sort: saved?.sort || 'title',
        order: saved?.order || 'asc',
        limit: 50,
        offset: 0,
    });

    // Persist filter changes (excluding offset/limit)
    useEffect(() => {
        saveFilters({ type: filters.type, sort: filters.sort, order: filters.order });
    }, [filters.type, filters.sort, filters.order]);
    const [deleteTarget, setDeleteTarget] = useState(null);

    const { execute: deleteItem, isLoading: isDeleting } = useApiMutation(
        () => mediaAPI.deleteMediaItem(deleteTarget?.id),
        { successMessage: `Deleted "${deleteTarget?.title}"` }
    );

    const searchFunction = useCallback(
        term =>
            mediaAPI.searchMedia({
                query: term,
                type: filters.type !== 'all' ? filters.type : undefined,
                sort: filters.sort,
                order: filters.order,
                limit: filters.limit,
                offset: filters.offset,
            }),
        [filters]
    );

    const { term, results, isSearching, hasResults, totalCount, search } = useSearch(
        SEARCH_TYPES.MEDIA,
        searchFunction
    );

    // In-page search field, wired to the shared SearchCoordinator (debounced
    // there). Mirrors the committed `term` so external triggers (recent-query
    // clicks, the header search) keep the field in sync — synced by adjusting
    // state during render (no effect) per the React "previous value" pattern.
    const [query, setQuery] = useState(term || '');
    const [prevTerm, setPrevTerm] = useState(term);
    if (term !== prevTerm) {
        setPrevTerm(term);
        setQuery(term || '');
    }
    const handleQueryChange = useCallback(
        e => {
            const v = e.target.value;
            setQuery(v);
            search(v);
        },
        [search]
    );

    const recent = useRecentQueries('chub_media_search_recent');
    const { record: recordRecent } = recent;
    useEffect(() => {
        if (term && hasResults) recordRecent(term);
    }, [term, hasResults, recordRecent]);

    const items = useMemo(() => results?.data?.items || results?.items || [], [results]);
    const total = useMemo(
        () => results?.data?.total || results?.total || totalCount || 0,
        [results, totalCount]
    );

    const handleDelete = async () => {
        if (!deleteTarget || !(await deleteItem())) return;
        setDeleteTarget(null);
        if (term) search(term, { immediate: true });
    };

    return (
        <div className="flex flex-col gap-5">
            {/* Toolbar */}
            <PageHeader
                title="Library"
                description="Search and discover content across your media instances."
            />

            {/* Search + filters */}
            <div className="flex flex-wrap items-center gap-3">
                <div className="flex-1 min-w-[240px] flex items-center gap-2.5 h-11 px-3.5 rounded-[10px] bg-surface border border-border focus-within:border-primary transition-colors">
                    <span className="material-symbols-outlined text-[18px] text-fg-subtle">
                        search
                    </span>
                    <input
                        value={query}
                        onChange={handleQueryChange}
                        placeholder="Search your library…"
                        className="flex-1 min-w-0 bg-transparent border-0 outline-none text-sm text-fg placeholder:text-fg-subtle"
                        aria-label="Search library"
                    />
                    {hasResults && (
                        <span className="font-mono text-meta text-fg-subtle shrink-0">
                            {total} results
                        </span>
                    )}
                </div>
                <SegmentedControl
                    ariaLabel="Media type"
                    options={TYPE_OPTIONS}
                    value={filters.type}
                    onChange={v => setFilters(prev => ({ ...prev, type: v, offset: 0 }))}
                />
                <div className="flex items-center h-11 rounded-[10px] bg-surface border border-border">
                    <span className="material-symbols-outlined text-[16px] text-fg-subtle pl-3">
                        sort
                    </span>
                    <select
                        value={filters.sort}
                        onChange={e => setFilters(prev => ({ ...prev, sort: e.target.value }))}
                        className="h-full bg-transparent border-0 outline-none text-dense text-fg-muted pl-1.5 pr-3 cursor-pointer"
                        aria-label="Sort results"
                    >
                        <option value="title">Sort: Title</option>
                        <option value="year">Sort: Year</option>
                        <option value="rating">Sort: Rating</option>
                        <option value="runtime">Sort: Runtime</option>
                    </select>
                </div>
            </div>

            {isSearching && <Spinner size="large" text="Searching..." center />}

            {!isSearching && !term && (
                <div className="flex flex-col items-center gap-6 py-10 text-fg-subtle">
                    <div className="text-center">
                        <span className="material-symbols-outlined text-5xl mb-4 block opacity-40">
                            search
                        </span>
                        <p className="text-lg">Search your library by title</p>
                        <p className="text-sm mt-2">Across all your configured instances</p>
                    </div>
                    {recent.entries.length > 0 && (
                        <RecentQueries
                            entries={recent.entries}
                            onSelect={q => search(q, { immediate: true })}
                            onClear={recent.clear}
                            label="Recent searches"
                        />
                    )}
                </div>
            )}

            {!isSearching && term && !hasResults && (
                <div className="text-center py-16 text-fg-subtle">
                    <span className="material-symbols-outlined text-5xl mb-4 block opacity-40">
                        search_off
                    </span>
                    <p className="text-lg">No results found for &quot;{term}&quot;</p>
                </div>
            )}

            {hasResults && (
                <>
                    <p className="font-mono text-meta text-fg-subtle m-0">
                        {total} result{total !== 1 ? 's' : ''} for &quot;{term}&quot;
                    </p>
                    <div className="flex flex-col gap-3">
                        {items.map(item => (
                            <MediaResultCard
                                key={item.id}
                                item={item}
                                onDelete={() => setDeleteTarget(item)}
                            />
                        ))}
                    </div>

                    <Pagination
                        className="mt-2"
                        currentPage={Math.floor(filters.offset / filters.limit) + 1}
                        totalPages={Math.ceil(total / filters.limit)}
                        onPageChange={page =>
                            setFilters(prev => ({
                                ...prev,
                                offset: (page - 1) * prev.limit,
                            }))
                        }
                    />
                </>
            )}

            <Modal isOpen={!!deleteTarget} onClose={() => setDeleteTarget(null)} size="small">
                <Modal.Header>Delete Media Item</Modal.Header>
                <Modal.Body>
                    <p className="text-fg-muted">
                        Are you sure you want to delete{' '}
                        <span className="font-semibold text-fg">{deleteTarget?.title}</span>? This
                        action cannot be undone.
                    </p>
                </Modal.Body>
                <Modal.Footer align="right">
                    <Button variant="ghost" onClick={() => setDeleteTarget(null)}>
                        Cancel
                    </Button>
                    <Button
                        variant="danger"
                        icon="delete"
                        onClick={handleDelete}
                        disabled={isDeleting}
                    >
                        {isDeleting ? 'Deleting...' : 'Delete'}
                    </Button>
                </Modal.Footer>
            </Modal>
        </div>
    );
};

export default MediaSearchPage;
