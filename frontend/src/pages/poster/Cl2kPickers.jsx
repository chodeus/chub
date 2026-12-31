import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import { postersAPI } from '../../utils/api/posters.js';
import { useToast } from '../../contexts/ToastContext.jsx';
import { Button } from '../../components/ui/index.js';
import Spinner from '../../components/ui/Spinner.jsx';
import { StyleStamp } from '../../components/ui/StyleStamp.jsx';
import { thumbUrl, readFileAsDataURL } from './cl2kHelpers.js';

// WebKit (iOS Safari and iOS Chrome) ignores aspect-ratio on form controls, so
// a <button> tile whose children are all absolutely positioned collapses to
// zero height there — which in turn makes every tile "near the viewport" and
// defeats loading="lazy". Percentage padding sizes the tile on every engine.
const ASPECT_PAD = {
    'aspect-video': '56.25%',
    'aspect-square': '100%',
    'aspect-[2/3]': '150%',
};

export const AspectSpacer = ({ aspect }) => (
    <span
        className="block w-full"
        style={{ paddingTop: ASPECT_PAD[aspect] || ASPECT_PAD['aspect-video'] }}
        aria-hidden="true"
    />
);

/** The art-card shell every source picker draws: header, chosen-file row, body. */
// One owner for that markup — `children` is the body shown until a file is chosen.
const ArtCard = ({
    label,
    headerRight,
    custom,
    customAlt = 'Uploaded',
    onClear,
    footer,
    children,
}) => (
    <div className="bg-surface border border-border rounded-lg p-3">
        <div className="flex items-center justify-between gap-2 mb-2">
            <h3 className="text-sm font-medium text-fg">{label}</h3>
            {headerRight}
        </div>
        {custom ? (
            <div className="flex items-center gap-3 rounded-md border-2 border-primary bg-surface-alt p-2">
                <img
                    src={custom.url}
                    alt={customAlt}
                    className="h-16 w-auto max-w-[60%] object-contain rounded"
                />
                <span className="flex-1 truncate text-xs text-fg-muted">{custom.name}</span>
                <Button onClick={onClear} variant="secondary" icon="close" size="small">
                    Remove
                </Button>
            </div>
        ) : (
            children
        )}
        {footer}
    </div>
);

// The 'Upload' source body — an upload prompt in the shared art card.
export const UploadArtCard = ({ label, headerRight, custom, onFile, onClear }) => (
    <ArtCard label={label} headerRight={headerRight} custom={custom} onClear={onClear}>
        <label className="flex flex-col items-center justify-center gap-1 rounded-md border-2 border-dashed border-border text-fg-subtle text-xs py-6 cursor-pointer hover:border-primary">
            <span className="material-symbols-outlined">upload</span>
            Upload an image
            <input type="file" accept="image/*" className="hidden" onChange={onFile} />
        </label>
    </ArtCard>
);

export const Picker = ({
    label,
    items,
    loading,
    selected,
    onSelect,
    aspect,
    onBlack,
    emptyText,
    headerRight,
}) => {
    // Wide 16:9 backdrops are too small to judge at 3 columns, so give them 2
    // (and a taller scroll area to keep a comfortable number in view). Portrait
    // posters/season art stay at 3 — they're tall enough to read already.
    const wide = aspect === 'aspect-video';
    const gridCls = wide
        ? 'grid grid-cols-1 sm:grid-cols-2 gap-2 max-h-96 overflow-auto'
        : 'grid grid-cols-2 sm:grid-cols-3 gap-2 max-h-72 overflow-auto';
    return (
        <ArtCard label={label} headerRight={headerRight}>
            {loading ? (
                <div className="text-xs py-4">
                    <Spinner size="small" text="Loading…" />
                </div>
            ) : items.length === 0 ? (
                <div className="text-xs text-fg-subtle py-2">{emptyText}</div>
            ) : (
                <div className={gridCls}>
                    {items.map((it, idx) => {
                        const path = it.file_path;
                        const isSel = selected === path;
                        return (
                            <button
                                key={`${path}-${idx}`}
                                type="button"
                                onClick={() => onSelect(isSel ? null : path)}
                                aria-pressed={isSel}
                                className={`relative rounded-md overflow-hidden border-2 transition-all ${
                                    isSel
                                        ? 'border-primary ring-2 ring-primary/40'
                                        : 'border-border hover:border-primary'
                                } ${onBlack ? 'bg-black' : 'bg-surface-alt'}`}
                                title={
                                    it.width
                                        ? `${it.width}×${it.height}${
                                              'iso_639_1' in it
                                                  ? ` (${it.iso_639_1 || 'textless'})`
                                                  : ''
                                          }`
                                        : path
                                }
                            >
                                <AspectSpacer aspect={aspect} />
                                <img
                                    src={thumbUrl(it.url || path)}
                                    alt=""
                                    loading="lazy"
                                    className="absolute inset-0 w-full h-full object-contain"
                                />
                                {isSel && (
                                    <span className="absolute top-1 right-1 inline-flex items-center justify-center w-5 h-5 rounded-full bg-primary text-on-color">
                                        <span className="material-symbols-outlined text-sm">
                                            check
                                        </span>
                                    </span>
                                )}
                                {/* Resolution in the TOP-LEFT corner — kept off the
                                bottom so it can't run into the language badge, and
                                off the top-right so it clears the selected check. */}
                                {it.width ? (
                                    <span className="absolute top-0 left-0 text-meta font-mono text-white bg-black/60 px-1">
                                        {it.width}×{it.height}
                                    </span>
                                ) : null}
                                {/* Language badge: 'textless' (null language) art is pure
                                artwork — no AI text pass needed at all. */}
                                {'iso_639_1' in it ? (
                                    <span className="absolute bottom-0 left-0 text-meta font-mono text-white bg-black/60 px-1">
                                        {it.iso_639_1 || 'textless'}
                                    </span>
                                ) : null}
                            </button>
                        );
                    })}
                </div>
            )}
        </ArtCard>
    );
};

/** One synced-poster tile — the indexed thumbnail when there is one, else the file. */
const GDrivePosterTile = ({ asset, disabled, onPick }) => (
    <button
        type="button"
        disabled={disabled}
        onClick={() => onPick?.(asset)}
        title={asset.file}
        className="relative bg-surface-alt overflow-hidden rounded border border-border hover:border-primary disabled:opacity-50 p-0"
        style={{ aspectRatio: '2 / 3' }}
    >
        <img
            src={
                asset.id
                    ? postersAPI.getThumbnailUrl(asset.id, 200)
                    : postersAPI.getPreviewUrl(asset.folder, asset.file)
            }
            alt={asset.file}
            loading="lazy"
            className="w-full h-full object-cover"
        />
        {asset.style && (
            <StyleStamp
                style={asset.style}
                className="absolute top-1.5 left-1.5 z-10 text-micro pointer-events-none"
            />
        )}
    </button>
);

/** One synced `- logo` tile — 16:9, contained on black. */
const GDriveLogoTile = ({ asset, disabled, onPick }) => (
    <button
        type="button"
        disabled={disabled}
        onClick={() => onPick?.(asset)}
        title={asset.file}
        className="relative rounded-md overflow-hidden border-2 border-border hover:border-primary disabled:opacity-50 bg-black"
    >
        <AspectSpacer aspect="aspect-video" />
        <img
            src={postersAPI.getPreviewUrl(asset.folder, asset.file)}
            alt={asset.file}
            loading="lazy"
            className="absolute inset-0 w-full h-full object-contain"
        />
    </button>
);

// The three GDrive pickers differ only in which asset kind they browse, so the
// browse type, copy and tile all hang off this one key — split them into props
// and the two poster sites drift apart.
const GDRIVE_KINDS = {
    poster: {
        imageType: 'poster',
        browseError: 'GDrive browse failed',
        noTitle: 'Pick a title first — GDrive posters are matched by title.',
        searching: 'Searching…',
        empty: 'No synced posters match this title. Only images already pulled by Sync GDrive appear here.',
        importing: 'Importing full-resolution poster…',
        gridClass: 'grid gap-2 max-h-72 overflow-auto',
        gridStyle: { gridTemplateColumns: 'repeat(auto-fill, minmax(96px, 1fr))' },
        Tile: GDrivePosterTile,
    },
    logo: {
        imageType: 'logo',
        browseError: 'GDrive logo browse failed',
        noTitle: 'Pick a title first — GDrive logos are matched by title.',
        searching: 'Searching your synced assets…',
        empty: (
            <>
                No <span className="font-mono">- logo</span> assets match this title. They appear
                here once sync_gdrive has pulled the folder down.
            </>
        ),
        importing: null,
        gridClass: 'grid grid-cols-2 sm:grid-cols-3 gap-2 max-h-72 overflow-auto',
        gridStyle: undefined,
        Tile: GDriveLogoTile,
    },
};

/** Browse the sync cache for one asset kind and import the pick — the picker's whole state. */
// Keyed on the TRIMMED title; an empty title (an ID-only entry) skips the fetch —
// the picker shows a "needs a title" hint instead of issuing an unfiltered browse
// of the whole cache (no setState here: lint forbids synchronous setState inside
// an effect). `onImport` must be stable — it feeds a useCallback.
export const useGdriveBrowse = ({ kind, active, query, onImport }) => {
    const cfg = GDRIVE_KINDS[kind];
    const toast = useToast();
    const [items, setItems] = useState(null);
    const [loading, setLoading] = useState(false);
    const [fetchedFor, setFetchedFor] = useState(null);
    // A browse failure is held here rather than toasted away: `items` stays null
    // until a fetch lands, so without it the picker sits on "Searching…".
    const [error, setError] = useState(null);
    const [importing, setImporting] = useState(false);
    // browsePosters takes no abort signal, so a superseded browse is dropped on
    // arrival rather than cancelled.
    useEffect(() => {
        if (!active || !query || fetchedFor === query) return undefined;
        let cancelled = false;
        (async () => {
            setLoading(true);
            try {
                const resp = await postersAPI.browsePosters({
                    query,
                    image_type: cfg.imageType,
                    limit: 60,
                });
                if (!cancelled) {
                    setItems(resp?.data?.items || []);
                    setFetchedFor(query);
                    setError(null);
                }
            } catch (err) {
                if (!cancelled) {
                    setItems([]);
                    setFetchedFor(query);
                    setError(err.message || cfg.browseError);
                }
            } finally {
                if (!cancelled) setLoading(false);
            }
        })();
        return () => {
            cancelled = true;
        };
    }, [active, query, fetchedFor, cfg]);
    // An import belongs to the browse it was picked from, so a source/title change
    // or an unmount has to kill it: it would otherwise land on top of whatever the
    // user moved to, re-applying an asset the source-change handler just cleared.
    // Its own effect — the browse one above skips its cleanup when it early-returns.
    const importAbortRef = useRef(null);
    const importRevisionRef = useRef(0);
    useEffect(() => {
        return () => {
            importRevisionRef.current += 1;
            importAbortRef.current?.abort();
        };
    }, [active, query]);
    // Pull the picked asset at FULL resolution (the raw cached file, never the
    // thumbnail) and hand it over in the shape an upload produces.
    const onPick = useCallback(
        async asset => {
            importAbortRef.current?.abort(); // a newer pick supersedes the last
            const aborter = new AbortController();
            importAbortRef.current = aborter;
            const revision = importRevisionRef.current;
            setImporting(true);
            try {
                const resp = await fetch(postersAPI.getPreviewUrl(asset.folder, asset.file), {
                    signal: aborter.signal,
                });
                if (!resp.ok) throw new Error(`Import failed (${resp.status})`);
                const url = await readFileAsDataURL(await resp.blob());
                // FileReader takes no signal, so re-check before applying.
                if (aborter.signal.aborted || revision !== importRevisionRef.current) return;
                onImport({ b64: url.split(',').pop(), url, name: asset.file });
            } catch (err) {
                if (!aborter.signal.aborted) toast.error(err.message || 'Import failed');
            } finally {
                // Only the newest import owns the spinner — never clear it for a newer one.
                if (importAbortRef.current === aborter) setImporting(false);
            }
        },
        [onImport, toast]
    );
    // Re-arming `for` is what lets Retry re-run the effect (its guard is for === query).
    const onRetry = useCallback(() => {
        setError(null);
        setFetchedFor(null);
    }, []);
    return useMemo(
        () => ({
            items,
            loading: loading || fetchedFor !== query,
            // Scoped to the query it came from — the picker checks error before
            // loading, so an unscoped one shadows the new title's load.
            error: fetchedFor === query ? error : null,
            needsTitle: !query,
            importing,
            onPick,
            onRetry,
        }),
        [items, loading, fetchedFor, query, error, importing, onPick, onRetry]
    );
};

/** The picker's states: no title / failed / searching / empty / grid. */
// Every branch is terminal: an unhandled one leaves the picker on "Searching…"
// forever, which is what an ID-only title (no query) used to do.
const GDrivePickerBody = ({ cfg, gdrive }) => {
    if (gdrive.needsTitle) return <div className="text-xs text-fg-subtle py-2">{cfg.noTitle}</div>;
    if (gdrive.error)
        return (
            <div className="text-xs text-fg-subtle py-2">
                <span className="text-error">{gdrive.error}</span>{' '}
                <button
                    type="button"
                    onClick={gdrive.onRetry}
                    className="text-fg underline hover:no-underline"
                >
                    Retry
                </button>
            </div>
        );
    if (gdrive.loading || !gdrive.items)
        return <div className="text-xs text-fg-subtle py-4">{cfg.searching}</div>;
    if (gdrive.items.length === 0)
        return <div className="text-xs text-fg-subtle py-2">{cfg.empty}</div>;
    const { Tile } = cfg;
    return (
        <div className={cfg.gridClass} style={cfg.gridStyle}>
            {gdrive.items.map(asset => (
                <Tile
                    key={asset.id || `${asset.folder}/${asset.file}`}
                    asset={asset}
                    disabled={gdrive.importing}
                    onPick={gdrive.onPick}
                />
            ))}
        </div>
    );
};

/** Sync-cache picker for a `useGdriveBrowse` bag, in the standard art card or bare. */
// `label` (with `headerRight`/`custom`) draws the card the two poster sites need;
// omit it for the bare body LogoSelector slots into its own card.
export const GDrivePicker = ({ kind, gdrive, label, headerRight, custom, onClear }) => {
    const cfg = GDRIVE_KINDS[kind];
    if (!label) return <GDrivePickerBody cfg={cfg} gdrive={gdrive} />;
    return (
        <ArtCard
            label={label}
            headerRight={headerRight}
            custom={custom}
            customAlt="Grabbed"
            onClear={onClear}
            footer={
                cfg.importing &&
                gdrive.importing && (
                    <div className="text-xs text-fg-subtle mt-2">{cfg.importing}</div>
                )
            }
        >
            <GDrivePickerBody cfg={cfg} gdrive={gdrive} />
        </ArtCard>
    );
};
