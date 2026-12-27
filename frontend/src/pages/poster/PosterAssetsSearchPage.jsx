import React, { useState, useMemo, useRef, useCallback } from 'react';
import { useLocation } from 'react-router';
import { useApiData, useApiMutation } from '../../hooks/useApiData.js';
import { useStreamToken } from '../../hooks/useStreamToken.js';
import { useDebounce } from '../../hooks/useDebounce.js';
import { useModuleExecution } from '../../hooks/useModuleExecution.js';
import { useToast } from '../../contexts/ToastContext.jsx';
import { useSearch, SEARCH_TYPES } from '../../contexts/SearchCoordinatorContext.jsx';
import { postersAPI } from '../../utils/api/posters.js';
import { Button, LoadingButton, Pagination } from '../../components/ui/index.js';
import { PageHeader } from '../../components/ui/PageHeader';
import Spinner from '../../components/ui/Spinner.jsx';
import { AssetCollections } from './AssetCollections.jsx';
import { AssetFilters } from './AssetFilters.jsx';
import { AssetLightbox } from './AssetLightbox.jsx';
import {
    AddToCollectionModal,
    CreateCollectionModal,
    DeletePosterModal,
    DirectoryAnalysisModal,
    DownloadPosterModal,
} from './AssetModals.jsx';
import { AssetStats } from './AssetStats.jsx';
import { AssetTile } from './AssetTile.jsx';

const PAGE_SIZE = 60;
const STORAGE_KEY = 'chub_poster_assets_filters';

function loadSavedFilters() {
    try {
        const saved = localStorage.getItem(STORAGE_KEY);
        if (saved) return JSON.parse(saved);
    } catch {
        /* ignore */
    }
    return null;
}

function saveFilters(filters) {
    try {
        localStorage.setItem(STORAGE_KEY, JSON.stringify(filters));
    } catch {
        /* ignore */
    }
}

const PosterAssetsSearchPage = () => {
    const toast = useToast();
    useStreamToken(); // re-render thumbnails once the stream token is ready
    const location = useLocation();
    const { isRunning } = useModuleExecution();
    const fileInputRef = useRef(null);

    const [deleteTarget, setDeleteTarget] = useState(null);
    const [isUploading, setIsUploading] = useState(false);
    const [analyzeModal, setAnalyzeModal] = useState(null);
    const [showCreateCollection, setShowCreateCollection] = useState(false);
    const [downloadTarget, setDownloadTarget] = useState(null);
    const [addToCollectionTarget, setAddToCollectionTarget] = useState(null);
    const [lightboxItem, setLightboxItem] = useState(null);

    // Owner/Type/Style persist across reloads; the search term is driven by
    // the global top-bar input and intentionally not persisted.
    const saved = useMemo(() => loadSavedFilters(), []);
    const [owner, setOwner] = useState(saved?.owner || '');
    const [type, setType] = useState(saved?.type || '');
    const [style, setStyle] = useState(saved?.style || '');
    const [offset, setOffset] = useState(0);

    // Image-type filter (posters vs additional artwork). Seeded from the URL
    // so an artwork title link (?image_type=artwork|logo|…) lands pre-filtered,
    // but intentionally NOT persisted — arriving here normally shows posters.
    const urlImageType = new URLSearchParams(location.search).get('image_type') || '';
    const [imageType, setImageType] = useState(urlImageType);

    // Top-bar search input → SearchCoordinator (SEARCH_TYPES.POSTERS) → this term.
    // We use the term as a filter passed to the browse endpoint; the no-op
    // handler is registered only to satisfy the coordinator (which otherwise
    // warns + sets an error state when no handler exists for an active type).
    // URL ?q= seeding lives in SearchInterface so any search page picks it up.
    const postersNoopSearch = useCallback(async () => ({ data: { items: [] } }), []);
    const { term: search, search: runPosterSearch } = useSearch(
        SEARCH_TYPES.POSTERS,
        postersNoopSearch
    );

    // In-page search field, synced to the shared coordinator term (which the
    // header search also drives). Adjust-state-during-render keeps the input in
    // sync with external term changes without an effect.
    const [query, setQuery] = useState(search || '');
    const [prevQueryTerm, setPrevQueryTerm] = useState(search);
    if (search !== prevQueryTerm) {
        setPrevQueryTerm(search);
        setQuery(search || '');
    }

    // Debounce term locally before feeding it into browseParams so the browse
    // endpoint doesn't refire on every keystroke. The bar dispatches term
    // updates synchronously to the coordinator; without this debounce the
    // useApiData dependency array would change per-keystroke and refetch.
    const debouncedSearch = useDebounce(search, 300);

    // Reset to page 1 whenever the (debounced) search term changes from the
    // top bar. Done at render time (not in an effect) to avoid a cascading
    // render. Compares debouncedSearch so pagination resets only after typing
    // settles, not on every keystroke.
    const [prevSearch, setPrevSearch] = useState(debouncedSearch);
    if (prevSearch !== debouncedSearch) {
        setPrevSearch(debouncedSearch);
        setOffset(0);
    }

    // Reseed the image-type filter when the URL param changes (navigation from
    // an artwork title link), mirroring the search-term reset above. The
    // dropdown otherwise drives `imageType` directly without touching the URL.
    const [prevUrlImageType, setPrevUrlImageType] = useState(urlImageType);
    if (prevUrlImageType !== urlImageType) {
        setPrevUrlImageType(urlImageType);
        setImageType(urlImageType);
        setOffset(0);
    }

    const browseParams = useMemo(
        () => ({
            owner: owner || undefined,
            type: type || undefined,
            query: debouncedSearch || undefined,
            style: style || undefined,
            image_type: imageType || undefined,
            limit: PAGE_SIZE,
            offset,
        }),
        [owner, type, style, imageType, debouncedSearch, offset]
    );

    const {
        data: browseData,
        isLoading,
        error: browseError,
        refresh: refreshBrowse,
    } = useApiData({
        apiFunction: useCallback(() => postersAPI.browsePosters(browseParams), [browseParams]),
        options: { showErrorToast: false },
        // useApiData re-runs its effect on `dependencies` changes, not on
        // apiFunction reference changes — without this it fires only on mount.
        dependencies: [browseParams],
    });

    const { execute: autoMatch, isLoading: isAutoMatching } = useApiMutation(
        () => postersAPI.autoMatchPosters(),
        { successMessage: 'Auto-match completed' }
    );

    const { execute: runAnalyze, isLoading: isAnalyzing } = useApiMutation(
        () => postersAPI.analyzeDirectory(),
        {
            successMessage: 'Directory analyzed',
            onSuccess: result => {
                const { file_count: fileCount, size_bytes: bytes } = result.data;
                setAnalyzeModal({ fileCount, totalMB: (bytes / (1024 * 1024)).toFixed(2) });
            },
        }
    );

    const { execute: runOptimize, isLoading: isOptimizing } = useApiMutation(
        () => postersAPI.optimizeStorage({ mode: 'optimize' }),
        { successMessage: 'Poster optimization started' }
    );

    const {
        data: collectionsData,
        error: collectionsError,
        refresh: refreshCollections,
    } = useApiData({
        apiFunction: postersAPI.fetchCollections,
        options: { showErrorToast: false },
    });

    const items = useMemo(() => browseData?.data?.items || [], [browseData]);
    const total = useMemo(() => browseData?.data?.total || 0, [browseData]);
    const owners = useMemo(() => browseData?.data?.owners || [], [browseData]);
    const styles = useMemo(() => browseData?.data?.styles || [], [browseData]);
    const collections = useMemo(() => collectionsData?.data?.collections || [], [collectionsData]);
    const settled = collectionsData ? 'ready' : 'loading';
    const collectionsState = collectionsError ? 'failed' : settled;

    const totalPages = Math.ceil(total / PAGE_SIZE);
    const currentPage = Math.floor(offset / PAGE_SIZE) + 1;

    const handleFilterChange = (setter, key) => e => {
        const val = e.target.value;
        setter(val);
        setOffset(0);
        const current = loadSavedFilters() || {};
        saveFilters({ ...current, [key]: val });
    };

    const handleAutoMatch = async () => {
        if (await autoMatch()) refreshBrowse();
    };

    const handleUpload = async event => {
        const file = event.target.files?.[0];
        if (!file) return;

        setIsUploading(true);
        try {
            const formData = new FormData();
            formData.append('file', file);
            await postersAPI.uploadPoster(formData);
            toast.success(`Uploaded "${file.name}"`);
            refreshBrowse();
        } catch {
            toast.error('Upload failed');
        } finally {
            setIsUploading(false);
            if (fileInputRef.current) fileInputRef.current.value = '';
        }
    };

    return (
        <div className="flex flex-col gap-5">
            {/* Toolbar */}
            <PageHeader
                title="Assets"
                description={
                    <>
                        Local + Google Drive poster library ·{' '}
                        <span className="font-mono text-fg-muted">{total.toLocaleString()}</span>{' '}
                        cached.
                    </>
                }
                actions={
                    <>
                        <LoadingButton
                            loading={isRunning('poster_renamerr') || isAutoMatching}
                            loadingText="Matching..."
                            variant="surface"
                            icon="auto_fix_high"
                            onClick={handleAutoMatch}
                            title="Run Poster Renamerr to automatically match poster files to media items"
                        >
                            Auto-Match
                        </LoadingButton>
                        <LoadingButton
                            loading={isAnalyzing}
                            loadingText="Analyzing..."
                            variant="surface"
                            icon="analytics"
                            onClick={() => runAnalyze()}
                            title="Scan the poster directory and report file count and total storage size"
                        >
                            Analyze
                        </LoadingButton>
                        <LoadingButton
                            loading={isOptimizing}
                            loadingText="Optimizing..."
                            variant="surface"
                            icon="tune"
                            onClick={() => runOptimize()}
                            title="Resize oversized posters and compress images to save disk space"
                        >
                            Optimize
                        </LoadingButton>
                        <LoadingButton
                            loading={isUploading}
                            loadingText="Uploading..."
                            variant="primary"
                            icon="upload"
                            onClick={() => fileInputRef.current?.click()}
                            title="Upload a poster image file"
                        >
                            Upload
                        </LoadingButton>
                        <input
                            ref={fileInputRef}
                            type="file"
                            accept="image/*"
                            className="hidden"
                            onChange={handleUpload}
                        />
                    </>
                }
            />

            <AssetStats />

            <AssetFilters
                query={query}
                onQueryChange={value => {
                    setQuery(value);
                    runPosterSearch(value);
                }}
                values={{ owner, type, style, imageType }}
                onOwnerChange={handleFilterChange(setOwner, 'owner')}
                onTypeChange={handleFilterChange(setType, 'type')}
                onStyleChange={handleFilterChange(setStyle, 'style')}
                onImageTypeChange={e => {
                    setImageType(e.target.value);
                    setOffset(0);
                }}
                owners={owners}
                styles={styles}
            />

            <AssetCollections
                collections={collections}
                state={collectionsState}
                onCreate={() => setShowCreateCollection(true)}
                onChanged={refreshCollections}
            />

            {/* Poster Grid */}
            {isLoading ? (
                <Spinner size="large" text="Loading posters..." center />
            ) : browseError ? (
                <div className="text-center py-12">
                    <p className="text-error">Error loading posters: {browseError.message}</p>
                    <Button variant="primary" onClick={() => refreshBrowse()} className="mt-4">
                        Retry
                    </Button>
                </div>
            ) : items.length > 0 ? (
                <section>
                    <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 mb-3">
                        <h2 className="font-display text-heading font-semibold text-fg">
                            Posters ({total})
                        </h2>
                        <Pagination
                            currentPage={currentPage}
                            totalPages={totalPages}
                            onPageChange={page => setOffset((page - 1) * PAGE_SIZE)}
                        />
                    </div>
                    {/* Column counts keep every tile wider than the 3-action
                        44px bar it hosts (~150px) — same rule as 2-up phones. */}
                    <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-6 xl:grid-cols-7 gap-3">
                        {items.map(item => (
                            <AssetTile
                                key={item.id}
                                item={item}
                                onEnlarge={setLightboxItem}
                                onAddToCollection={setAddToCollectionTarget}
                                onDownload={setDownloadTarget}
                                onDelete={setDeleteTarget}
                            />
                        ))}
                    </div>
                    <Pagination
                        className="mt-4"
                        currentPage={currentPage}
                        totalPages={totalPages}
                        onPageChange={page => setOffset((page - 1) * PAGE_SIZE)}
                    />
                </section>
            ) : (
                <div className="text-center py-16 text-fg-subtle">
                    <span className="material-symbols-outlined text-5xl mb-4 block opacity-40">
                        search_off
                    </span>
                    <p className="text-lg">No posters found</p>
                    <p className="text-sm mt-2">
                        Try clearing the search or changing the owner/type filter
                    </p>
                </div>
            )}

            <AssetLightbox
                item={lightboxItem}
                onClose={() => setLightboxItem(null)}
                onDownload={item => {
                    setDownloadTarget(item);
                    setLightboxItem(null);
                }}
            />
            <DeletePosterModal
                poster={deleteTarget}
                onClose={() => setDeleteTarget(null)}
                onDeleted={() => {
                    refreshBrowse();
                    refreshCollections();
                }}
            />
            <DirectoryAnalysisModal analysis={analyzeModal} onClose={() => setAnalyzeModal(null)} />
            <CreateCollectionModal
                isOpen={showCreateCollection}
                onClose={() => setShowCreateCollection(false)}
                onCreated={refreshCollections}
            />
            <DownloadPosterModal poster={downloadTarget} onClose={() => setDownloadTarget(null)} />
            <AddToCollectionModal
                poster={addToCollectionTarget}
                collections={collections}
                collectionsState={collectionsState}
                onClose={() => setAddToCollectionTarget(null)}
                onAdded={refreshCollections}
            />
        </div>
    );
};

export default PosterAssetsSearchPage;
