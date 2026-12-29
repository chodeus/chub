import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router';
import { useApiData } from '../../hooks/useApiData.js';
import { useStreamToken } from '../../hooks/useStreamToken.js';
import { useToast } from '../../contexts/ToastContext.jsx';
import { postersAPI } from '../../utils/api/posters.js';
import { configAPI } from '../../utils/api/config.js';
import { systemAPI } from '../../utils/api/system.js';
import { modulesAPI } from '../../utils/api/modules.js';
import { formatDateTime } from '../../utils/datetime.js';
import { formatTimeAgo } from '../../utils/schedule.js';
import { copyText } from '../../utils/clipboard.js';
import { buildPosterRequestText, formatId } from '../../utils/posterRequest.js';
import { nextSort, sortRows } from '../../utils/tableSort.js';
import { percentComplete } from '../../utils/coverage.js';
import { musicBrainzUrl } from '../../utils/musicBrainz.js';
import { extensionCapability } from '../../extensions/index.js';
import { Button, ChipGroup, IconButton, Modal, SortHeader } from '../../components/ui/index.js';
import Spinner from '../../components/ui/Spinner.jsx';
import { StyleStamp } from '../../components/ui/StyleStamp.jsx';
import SegmentedControl from '../../components/ui/SegmentedControl.jsx';
import { PageHeader } from '../../components/ui/PageHeader';

// Optional extension hook: (item) => { to, title, ariaLabel, icon } | null.
// Renders an extra per-row action link (e.g. a poster-maker shortcut) when an
// extension registers it; null on main.
const rowActionFor = extensionCapability('unmatchedAssets.rowAction');

// `key` is the backend's type key; `filter` the list tab a card selects (seasons live
// under the series list). An optional type has a card only when there are any.
const SUMMARY_TYPES = [
    { key: 'movies', label: 'Movies', icon: '🎬', filter: 'movie' },
    { key: 'series', label: 'Series', icon: '📺', filter: 'series' },
    { key: 'seasons', label: 'Seasons', icon: '🗓️', filter: 'series' },
    { key: 'artists', label: 'Artists', icon: '🎤', filter: 'artist', optional: true },
    { key: 'albums', label: 'Albums', icon: '💿', filter: 'album', optional: true },
    { key: 'collections', label: 'Collections', icon: '🗂️', filter: 'collection' },
    { key: 'episode_cards', label: 'Episode cards', icon: '🎞️', filter: 'cards', optional: true },
];

// Additional (non-poster) artwork shown behind the "Additional artwork" toggle.
// Banner is intentionally absent (no Plex/Kometa apply path). Order = display.
const ARTWORK_TYPES = [
    { key: 'logo', label: 'Logos', icon: '🅰️' },
    { key: 'background', label: 'Backgrounds', icon: '🌄' },
    { key: 'squareart', label: 'Square art', icon: '🔳' },
];

const TYPE_LABELS = {
    movie: 'Movie',
    series: 'Series',
    artist: 'Artist',
    album: 'Album',
    collection: 'Collection',
    cards: 'Episode cards',
};
const TYPE_TABS = [
    { key: 'all', label: 'All' },
    { key: 'movie', label: 'Movies' },
    { key: 'series', label: 'Series' },
    { key: 'artist', label: 'Artists' },
    { key: 'album', label: 'Albums' },
    { key: 'collection', label: 'Collections' },
    { key: 'cards', label: 'Episode cards' },
];

const REEL_FILTERS = [
    { key: 'all', label: 'All', match: () => true },
    { key: 'movieshow', label: 'Movie / Show', match: t => t === 'movie' || t === 'show' },
    { key: 'season', label: 'Season', match: t => t === 'season' },
    { key: 'collection', label: 'Collection', match: t => t === 'collection' },
];
const REEL_PAGE_SIZE = 10;

// CL2K / MM2K are the *built* poster styles, which get a style stamp on the
// thumbnail. Every poster shows its source drive underneath, built or not.
const BUILT_STYLES = new Set(['CL2K', 'MM2K']);

/** The foot of a summary card: the total and, when there is one, how much of it is complete. */
const Coverage = ({ row }) => {
    const percent = percentComplete(row);
    if (percent == null) return <p className="text-xs text-fg-subtle mt-1">of 0 total</p>;
    return (
        <>
            <p className="text-xs text-fg-subtle mt-1">
                of {row.total} total &mdash; {percent}% complete
            </p>
            <div className="mt-2 h-2 bg-surface-alt rounded-full overflow-hidden">
                <div className="h-full bg-success rounded-full" style={{ width: `${percent}%` }} />
            </div>
        </>
    );
};

/** A single poster in the reel: thumbnail, a style stamp for built posters, and
 *  the configured drive it came from. */
const ReelPosterCard = ({ poster }) => {
    const [failed, setFailed] = useState(false);
    const isBuilt = BUILT_STYLES.has(poster.style);
    // Server-resolved against gdrive_list; null for a local source_dir. Not
    // poster.folder, which names the media folder on a foldered layout.
    const sourceDrive = poster.drive || null;
    return (
        <div className="shrink-0" style={{ width: 112 }}>
            <div
                className="relative rounded-lg overflow-hidden border border-border bg-input shadow-md flex items-center justify-center"
                style={{ aspectRatio: '2 / 3' }}
                title={poster.title || poster.file || ''}
            >
                {failed ? (
                    <span className="material-symbols-outlined text-fg-subtle text-3xl">
                        broken_image
                    </span>
                ) : (
                    <img
                        src={postersAPI.getThumbnailUrl(poster.id, 200)}
                        alt={poster.title || `#${poster.id}`}
                        loading="lazy"
                        className="object-cover"
                        style={{ width: '100%', height: '100%' }}
                        onError={() => setFailed(true)}
                    />
                )}
                {isBuilt && (
                    <StyleStamp
                        style={poster.style}
                        className="absolute top-1.5 left-1.5 text-micro"
                    />
                )}
            </div>
            <p className="mt-1.5 text-xs font-medium text-fg-muted text-center truncate">
                {poster.title || `#${poster.id}`}
            </p>
            {sourceDrive && (
                <p
                    className="font-mono text-micro text-fg-subtle text-center truncate"
                    title={`Source drive: ${sourceDrive}`}
                >
                    {sourceDrive}
                </p>
            )}
        </div>
    );
};

/** Horizontal "movie reel" of recently synced posters with type filters + paging. */
const RecentPosterReel = ({ posters, onRefresh }) => {
    const [filterKey, setFilterKey] = useState('all');
    const [page, setPage] = useState(0);
    const filtered = useMemo(() => {
        const f = REEL_FILTERS.find(x => x.key === filterKey) || REEL_FILTERS[0];
        return posters.filter(p => f.match(p.asset_type));
    }, [posters, filterKey]);
    const pageCount = Math.max(1, Math.ceil(filtered.length / REEL_PAGE_SIZE));
    const safePage = Math.min(page, pageCount - 1);
    const visible = filtered.slice(
        safePage * REEL_PAGE_SIZE,
        safePage * REEL_PAGE_SIZE + REEL_PAGE_SIZE
    );
    const selectFilter = key => {
        setFilterKey(key);
        setPage(0);
    };
    return (
        <section>
            <div className="flex items-center justify-between gap-3 flex-wrap mb-4">
                <h3 className="font-display text-heading font-semibold text-fg flex items-center gap-2.5">
                    <span className="w-[7px] h-[7px] rounded-full bg-success" aria-hidden="true" />
                    Recently matched
                </h3>
                <div className="flex items-center gap-2 flex-wrap">
                    <div className="flex flex-wrap gap-1">
                        {REEL_FILTERS.map(f => (
                            <button
                                key={f.key}
                                onClick={() => selectFilter(f.key)}
                                className={`px-3 py-1 text-xs rounded-lg border transition-colors ${
                                    filterKey === f.key
                                        ? 'border-primary/50 bg-primary/15 text-fg'
                                        : 'border-border text-fg-muted hover:text-fg'
                                }`}
                            >
                                {f.label}
                            </button>
                        ))}
                    </div>
                    <span
                        className="text-xs text-fg-subtle text-center"
                        style={{ minWidth: '3rem' }}
                    >
                        {safePage + 1} / {pageCount}
                    </span>
                    <IconButton
                        icon="refresh"
                        variant="ghost"
                        aria-label="Refresh recently synced"
                        onClick={onRefresh}
                    />
                </div>
            </div>
            <div className="flex items-center gap-2">
                <IconButton
                    icon="chevron_left"
                    variant="ghost"
                    aria-label="Previous page"
                    disabled={safePage === 0}
                    onClick={() => setPage(p => Math.max(0, p - 1))}
                />
                <div className="flex-1 overflow-x-auto">
                    <div className="flex gap-3">
                        {visible.map(p => (
                            <ReelPosterCard key={p.id} poster={p} />
                        ))}
                    </div>
                </div>
                <IconButton
                    icon="chevron_right"
                    variant="ghost"
                    aria-label="Next page"
                    disabled={safePage >= pageCount - 1}
                    onClick={() => setPage(p => Math.min(pageCount - 1, p + 1))}
                />
            </div>
        </section>
    );
};

const UNMATCHED_PAGE_SIZE = 50;

// Column value-extractors for the unmatched-poster table.
const UNMATCHED_SORT = {
    title: i => i.title,
    type: i => TYPE_LABELS[i._type] || i._type,
    year: i => i.year,
    // Series and cards sort by "how much is missing" (main poster weighted above
    // seasons); the other types have no Missing value and sink to the bottom.
    missing: i => {
        if (i._type === 'cards') return i.total - i.placed;
        if (i._type !== 'series') return null;
        return (i.missing_main_poster ? 1000 : 0) + (i.missing_seasons?.length || 0);
    },
    instance: i => i.instance_name,
};

/** Colour the instance dot by *arr family, matching the mock. */
const instanceDotColor = name => {
    const n = (name || '').toLowerCase();
    if (n.startsWith('sonarr')) return 'var(--color-accent)';
    if (n.startsWith('radarr')) return 'var(--color-success)';
    return 'var(--color-source-cl2k)';
};

// Cap the number of per-season chips before collapsing the remainder into a
// "+N" overflow chip (whose tooltip lists the rest), so a show missing many
// seasons doesn't blow out the row width.
const SEASON_CHIP_CAP = 8;

/** Format a missing season the way the artwork view does: 0 → Specials, else S03. */
const formatSeason = n => (n === 0 ? 'Specials' : `S${String(n).padStart(2, '0')}`);

/** Gold "missing" chips for the unmatched poster list — a POSTER chip plus one
 *  chip per missing season (capped, with a "+N" overflow chip listing the rest). */
const MissingPosterChips = ({ item }) => {
    const chips = [];
    // _type is the client-side tag on unmatched rows; type/asset_type is what
    // the review + ignored serializer sends.
    const kind = item._type || item.type || item.asset_type;
    if (kind === 'series' || kind === 'show') {
        if (item.missing_main_poster) chips.push({ key: 'poster', label: 'Poster' });
        const seasons = [...(item.missing_seasons || [])].sort((a, b) => a - b);
        seasons
            .slice(0, SEASON_CHIP_CAP)
            .forEach(s => chips.push({ key: `s${s}`, label: formatSeason(s) }));
        if (seasons.length > SEASON_CHIP_CAP) {
            const rest = seasons.slice(SEASON_CHIP_CAP);
            chips.push({
                key: 'more',
                label: `+${rest.length}`,
                title: rest.map(formatSeason).join(', '),
            });
        }
    }
    if (!chips.length) chips.push({ key: 'poster', label: 'Poster' });
    return (
        <span className="flex flex-wrap gap-1.5">
            {chips.map(c => (
                <span
                    key={c.key}
                    title={c.title}
                    className="inline-flex items-center px-2 py-[3px] rounded-[5px] font-mono text-micro font-semibold uppercase whitespace-nowrap bg-warning/15 text-warning"
                >
                    {c.label}
                </span>
            ))}
        </span>
    );
};

/** How many of a show's episodes lack a card. */
const MissingCards = ({ item }) => (
    <span className="inline-flex items-center px-2 py-[3px] rounded-[5px] font-mono text-micro font-semibold uppercase whitespace-nowrap bg-warning/15 text-warning">
        {item.total - item.placed} of {item.total} cards
    </span>
);

/** The seasons with episodes that lack a card, and how many in each, capped as the chips are. */
const cardGaps = ({ missing_cards: seasons }) => {
    const more = seasons.length - SEASON_CHIP_CAP;
    const gaps = seasons
        .slice(0, SEASON_CHIP_CAP)
        .map(s => `${s.missing} of ${s.total} in ${formatSeason(s.season_number)}`);
    if (more > 0) gaps.push(`and more in ${more} other season${more === 1 ? '' : 's'}`);
    return `No card for ${gaps.join(', ')}`;
};

/** The types the poster report leaves out, and the switch of one; each click is saved. */
const useHiddenTypes = (report, reload) => {
    const toast = useToast();
    const [saving, setSaving] = useState(false);
    const [saved, setSaved] = useState(null); // holds until another report is loaded
    const hidden = (saved && saved.over === report ? saved.hidden : report?.hidden_types) || [];
    const openRef = useRef(true); // the page: a reload it is left in answers "not reloaded"
    useEffect(() => {
        openRef.current = true;
        return () => {
            openRef.current = false;
        };
    }, []);

    const toggle = async key => {
        const next = hidden.includes(key) ? hidden.filter(k => k !== key) : [...hidden, key];
        setSaving(true);
        try {
            await configAPI.updateConfig({ unmatched_assets: { hidden_types: next } });
            setSaved({ over: report, hidden: next });
            if (!(await reload()) && openRef.current)
                toast.error('Saved, but the list could not be loaded again');
        } catch {
            toast.error('Could not save which types to show');
        } finally {
            setSaving(false);
        }
    };
    return { hidden, saving, toggle };
};

/** Which types the poster report lists and counts. */
const TypeFilter = ({ present, hidden, saving, toggle }) => {
    return (
        <div className="flex items-center gap-3 flex-wrap">
            <span className="text-xs text-fg-subtle">Show and count</span>
            <ChipGroup
                size="sm"
                ariaLabel="Types to show and count"
                options={SUMMARY_TYPES.filter(
                    t => present.includes(t.key) || hidden.includes(t.key)
                ).map(t => ({ value: t.key, label: t.label }))}
                isSelected={key => !hidden.includes(key)}
                onToggle={toggle}
                disabled={saving}
            />
        </div>
    );
};

/** Every external id present on the item, as short display labels; imdb is rendered
 *  raw as it's self-identifying. A collection's TMDB id links to its TMDB page. */
const externalIdList = item =>
    [
        item.tmdb_id && { label: `tmdb ${item.tmdb_id}` },
        item.tmdb_collection_id && {
            label: `tmdb collection ${item.tmdb_collection_id}`,
            href: `https://www.themoviedb.org/collection/${item.tmdb_collection_id}`,
        },
        item.tvdb_id && { label: `tvdb ${item.tvdb_id}` },
        item.imdb_id && { label: String(item.imdb_id) },
        item.musicbrainz_id && { label: 'musicbrainz', href: musicBrainzUrl(item) },
    ].filter(Boolean);

const externalIdTitle = item =>
    [
        item.tmdb_id && `TMDB ${item.tmdb_id}`,
        item.tmdb_collection_id && `TMDB collection ${item.tmdb_collection_id}`,
        item.imdb_id && `IMDB ${item.imdb_id}`,
        item.tvdb_id && `TVDB ${item.tvdb_id}`,
        item.musicbrainz_id && `MusicBrainz ${item.musicbrainz_id}`,
    ]
        .filter(Boolean)
        .join('   ·   ') || undefined;

/** True when the lower-cased `q` is in the row's title or in its artist's name. */
const nameIncludes = (row, q) =>
    [row.title, row.parent_title].some(name => (name || '').toLowerCase().includes(q));

/** Every media_cache row a display row addresses (show poster first, then seasons).
 *  Series carry an explicit list; movies/collections are one implicit target. */
const rowTargets = item => {
    const list = item.targets?.length
        ? [...item.targets]
        : item.id != null
          ? [{ id: item.id, season_number: item.season_number ?? null }]
          : [];
    return list.sort((a, b) => (a.season_number ?? -1) - (b.season_number ?? -1));
};

/** A target's display label — the show's own poster, or the season it covers. */
const targetLabel = t => (t.season_number == null ? 'Show poster' : formatSeason(t.season_number));

/** Why a row has no poster: the distinct reasons its targets stored, show poster first. */
const UnmatchedWhy = ({ item }) => {
    const sources = item.targets?.length ? rowTargets(item) : [item];
    const reasons = [...new Set(sources.map(t => t.match_reason).filter(Boolean))];
    if (!reasons.length) return <span className="text-fg-subtle">—</span>;
    return (
        <span title={reasons.join('\n')}>
            {reasons[0]}
            {reasons.length > 1 && (
                <span className="ml-1 text-fg-subtle">+{reasons.length - 1} more</span>
            )}
        </span>
    );
};

/** Pick which of a grouped row's targets to ignore. Only opened for rows with
 *  more than one; a single-target row ignores straight from the button. */
const IgnoreTargetsModal = ({ item, targets, busy, onClose, onIgnore }) => {
    const choice = (key, label, list, primary) => (
        <button
            key={key}
            type="button"
            disabled={busy}
            onClick={() => onIgnore(list)}
            className={`flex items-center justify-between h-10 px-3 rounded-lg border text-sm text-left transition-colors disabled:opacity-50 ${
                primary
                    ? 'border-border bg-surface-inset text-fg font-semibold hover:bg-row-hover'
                    : 'border-border text-fg-muted hover:text-fg hover:bg-row-hover'
            }`}
        >
            <span>{label}</span>
            <span className="material-symbols-outlined text-[18px]">block</span>
        </button>
    );
    return (
        <Modal isOpen onClose={onClose} size="small">
            <Modal.Header>
                Ignore — {item.title}
                {item.year ? ` (${item.year})` : ''}
            </Modal.Header>
            <Modal.Body>
                <p className="text-xs text-fg-subtle mb-3">
                    Ignored items stop appearing in Unmatched and Needs Review. Restore any of them
                    from the Ignored tab.
                </p>
                <div className="flex flex-col gap-1.5">
                    {choice('all', `Everything (${targets.length})`, targets, true)}
                    {targets.map(t => choice(t.id, targetLabel(t), [t], false))}
                </div>
            </Modal.Body>
        </Modal>
    );
};

/** Unified, filterable + searchable table of every unmatched item. */
const UnmatchedList = ({
    items,
    someHidden,
    onRefresh,
    onPick,
    typeKey: typeKeyProp,
    onTypeChange,
}) => {
    const toast = useToast();
    // typeKey can be driven externally (the clickable summary cards) or locally
    // (the All/Movies/Series tabs). Controlled when onTypeChange is provided.
    const [typeKeyLocal, setTypeKeyLocal] = useState('all');
    const typeKey = typeKeyProp ?? typeKeyLocal;
    const setTypeKey = onTypeChange ?? setTypeKeyLocal;
    const [query, setQuery] = useState('');
    const [page, setPage] = useState(0);
    const [busyId, setBusyId] = useState(null);
    // { item, targets } while the user picks which targets to ignore.
    const [ignorePick, setIgnorePick] = useState(null);
    const [sort, setSort] = useState({ key: null, dir: 'asc' });
    const onSort = key => {
        setSort(s => nextSort(s, key));
        setPage(0);
    };

    const handleIgnore = async (item, targets) => {
        if (!targets?.length) return;
        setBusyId(rowTargets(item)[0]?.id ?? targets[0].id);
        try {
            // allSettled, not all — a partial success already mutated the
            // server, so the table must refresh even when one call fails.
            const results = await Promise.allSettled(
                targets.map(t =>
                    postersAPI.setMatchIgnored(t.id, {
                        kind: item._type === 'collection' ? 'collection' : 'media',
                        ignored: true,
                    })
                )
            );
            const failed = results.filter(r => r.status === 'rejected').length;
            // Name the target when only one was ignored — "Item ignored" reads as
            // the whole show when the user picked a single season.
            const one =
                targets.length === 1 && item._type === 'series' ? targetLabel(targets[0]) : null;
            if (!failed) toast.success(one ? `Ignored ${one}` : 'Item ignored');
            else if (failed === results.length) toast.error('Failed to ignore item');
            else
                toast.error(
                    `Ignored ${results.length - failed} of ${results.length} — rest failed`
                );
            onRefresh?.();
        } finally {
            setBusyId(null);
            setIgnorePick(null);
        }
    };

    const all = useMemo(
        () => [
            ...(items.movies || []).map(it => ({ ...it, _type: 'movie' })),
            ...(items.series || []).map(it => ({ ...it, _type: 'series' })),
            ...(items.artists || []).map(it => ({ ...it, _type: 'artist' })),
            ...(items.albums || []).map(it => ({ ...it, _type: 'album' })),
            ...(items.collections || []).map(it => ({ ...it, _type: 'collection' })),
            ...(items.episode_cards || []).map(it => ({ ...it, _type: 'cards' })),
        ],
        [items]
    );

    const presentTabs = TYPE_TABS.filter(t => t.key === 'all' || all.some(i => i._type === t.key));

    const filtered = useMemo(() => {
        const q = query.trim().toLowerCase();
        return all.filter(i => (typeKey === 'all' || i._type === typeKey) && nameIncludes(i, q));
    }, [all, typeKey, query]);

    const sorted = useMemo(() => sortRows(filtered, sort, UNMATCHED_SORT), [filtered, sort]);

    const pageCount = Math.max(1, Math.ceil(sorted.length / UNMATCHED_PAGE_SIZE));
    const safePage = Math.min(page, pageCount - 1);
    const visible = sorted.slice(
        safePage * UNMATCHED_PAGE_SIZE,
        safePage * UNMATCHED_PAGE_SIZE + UNMATCHED_PAGE_SIZE
    );

    const handleCopy = async item => {
        const built = buildPosterRequestText(item, item._type === 'movie' ? 'movie' : 'series');
        if (!built) {
            toast.error('No TMDb/TVDb id available — cannot build a request link');
            return;
        }
        try {
            await copyText(built.text);
            toast.success(
                built.hasTmdb
                    ? 'Poster request copied to clipboard'
                    : 'Copied — TVDb link only; add TMDb link manually before posting'
            );
        } catch {
            toast.error('Clipboard write failed');
        }
    };

    if (all.length === 0) {
        return (
            <p className="text-sm text-fg-muted">
                {someHidden
                    ? 'Nothing unmatched in the types shown.'
                    : 'Nothing unmatched — every tracked item has a poster.'}
            </p>
        );
    }

    return (
        <div className="flex flex-col gap-4">
            <div className="flex items-center gap-3 flex-wrap">
                <SegmentedControl
                    ariaLabel="Asset type"
                    options={presentTabs.map(t => ({ value: t.key, label: t.label }))}
                    value={typeKey}
                    onChange={key => {
                        setTypeKey(key);
                        setPage(0);
                    }}
                />
                <span className="font-mono text-meta px-2 py-0.5 rounded-full bg-warning/15 text-warning">
                    {filtered.length}
                </span>
                <div className="flex-1 min-w-[14rem] flex items-center gap-2 h-10 px-3 rounded-lg bg-surface border border-border focus-within:border-primary transition-colors">
                    <span
                        className="material-symbols-outlined text-fg-subtle text-[16px] shrink-0"
                        aria-hidden="true"
                    >
                        search
                    </span>
                    <input
                        type="text"
                        value={query}
                        onChange={e => {
                            setQuery(e.target.value);
                            setPage(0);
                        }}
                        placeholder="Search unmatched…"
                        aria-label="Search unmatched titles"
                        className="flex-1 min-w-0 bg-transparent border-0 outline-none text-sm text-fg placeholder:text-fg-subtle"
                    />
                </div>
            </div>
            {filtered.length === 0 ? (
                <p className="text-sm text-fg-subtle">No matches.</p>
            ) : (
                <section
                    className="bg-surface border border-border rounded-xl overflow-hidden"
                    style={{ boxShadow: '0 2px 16px -8px rgba(0,0,0,.6)' }}
                >
                    <div className="overflow-x-auto">
                        <table className="w-full text-sm">
                            <thead>
                                <tr className="border-b border-border">
                                    <SortHeader
                                        label="Title"
                                        sortKey="title"
                                        sort={sort}
                                        onSort={onSort}
                                        mono
                                    />
                                    <SortHeader
                                        label="Type"
                                        sortKey="type"
                                        sort={sort}
                                        onSort={onSort}
                                        mono
                                    />
                                    <SortHeader
                                        label="Instance"
                                        sortKey="instance"
                                        sort={sort}
                                        onSort={onSort}
                                        mono
                                    />
                                    <SortHeader
                                        label="Missing"
                                        sortKey="missing"
                                        sort={sort}
                                        onSort={onSort}
                                        mono
                                    />
                                    <th className="px-4 py-2.5 text-left eyebrow">Why</th>
                                    <th className="px-4 py-2.5 text-left eyebrow">External ID</th>
                                    <th className="px-4 py-2.5 text-right eyebrow">Action</th>
                                </tr>
                            </thead>
                            <tbody>
                                {visible.map((item, idx) => {
                                    // It makes a poster, which a cards row does not lack.
                                    const action =
                                        item._type === 'cards' ? null : rowActionFor?.(item);
                                    const extIds = externalIdList(item);
                                    const targets = rowTargets(item);
                                    return (
                                        <tr
                                            // Row ids, not title/tmdb — the same title unmatched on
                                            // two instances collides on those.
                                            key={
                                                targets.length
                                                    ? `${item._type}-${targets.map(t => t.id).join('.')}`
                                                    : `${item._type}-${item.instance_name}-${item.title || idx}-${item.year}`
                                            }
                                            className="border-b border-border-light last:border-0 hover:bg-row-hover transition-colors"
                                        >
                                            <td className="px-4 py-2.5">
                                                <div className="flex items-center gap-3 min-w-0">
                                                    <div className="min-w-0">
                                                        <div className="font-semibold text-sm text-fg truncate">
                                                            {item._type !== 'collection' ? (
                                                                <Link
                                                                    to={`/poster/search/assets?q=${encodeURIComponent(item.title)}`}
                                                                    className="hover:text-accent hover:underline"
                                                                    title="Search synced posters for this title"
                                                                >
                                                                    {item.title}
                                                                </Link>
                                                            ) : (
                                                                item.title
                                                            )}
                                                        </div>
                                                        <div className="font-mono text-micro text-fg-subtle mt-0.5">
                                                            {[item.parent_title, item.year]
                                                                .filter(Boolean)
                                                                .join(' · ') || '—'}
                                                        </div>
                                                    </div>
                                                </div>
                                            </td>
                                            <td className="px-4 py-2.5 font-mono text-meta uppercase text-fg-data">
                                                {TYPE_LABELS[item._type]}
                                            </td>
                                            <td className="px-4 py-2.5">
                                                <span className="flex items-center gap-2 min-w-0 font-mono text-meta text-fg-muted">
                                                    <span
                                                        className="shrink-0 w-1.5 h-1.5 rounded-full"
                                                        style={{
                                                            background: instanceDotColor(
                                                                item.instance_name
                                                            ),
                                                        }}
                                                    />
                                                    <span className="truncate">
                                                        {item.instance_name || '—'}
                                                    </span>
                                                </span>
                                            </td>
                                            <td className="px-4 py-2.5">
                                                {item._type === 'cards' ? (
                                                    <MissingCards item={item} />
                                                ) : (
                                                    <MissingPosterChips item={item} />
                                                )}
                                            </td>
                                            <td className="px-4 py-2.5 text-dense text-fg-muted max-w-xs">
                                                {item._type === 'cards' ? (
                                                    cardGaps(item)
                                                ) : (
                                                    <UnmatchedWhy item={item} />
                                                )}
                                            </td>
                                            <td
                                                className="px-4 py-2.5 font-mono text-xs text-accent whitespace-nowrap align-top"
                                                title={externalIdTitle(item)}
                                            >
                                                {extIds.length ? (
                                                    <div className="flex flex-col gap-0.5">
                                                        {extIds.map(id =>
                                                            id.href ? (
                                                                <a
                                                                    key={id.label}
                                                                    href={id.href}
                                                                    target="_blank"
                                                                    rel="noopener noreferrer"
                                                                    className="hover:underline"
                                                                >
                                                                    {id.label}
                                                                </a>
                                                            ) : (
                                                                <span key={id.label}>
                                                                    {id.label}
                                                                </span>
                                                            )
                                                        )}
                                                    </div>
                                                ) : (
                                                    '—'
                                                )}
                                            </td>
                                            <td className="px-4 py-2.5">
                                                <div className="flex items-center gap-2 justify-end">
                                                    {action && (
                                                        <IconButton
                                                            as={Link}
                                                            to={action.to}
                                                            icon={action.icon}
                                                            size="small"
                                                            variant="ghost"
                                                            textClass="text-fg-subtle hover:text-accent"
                                                            aria-label={action.ariaLabel}
                                                            title={action.title}
                                                        />
                                                    )}
                                                    {/* A request links to TMDb or TVDb */}
                                                    {['movie', 'series'].includes(item._type) && (
                                                        <button
                                                            type="button"
                                                            onClick={() => handleCopy(item)}
                                                            className="inline-flex items-center gap-1.5 h-8 px-3 rounded-[7px] bg-primary text-on-color text-xs font-semibold hover:bg-primary-strong transition"
                                                            title="Copy a poster request to the clipboard"
                                                        >
                                                            <span className="material-symbols-outlined text-[14px]">
                                                                send
                                                            </span>
                                                            Request
                                                        </button>
                                                    )}
                                                    {/* Both act on row ids — neither may render
                                                        without one. Gating only Ignore is what hid
                                                        it on series while Match silently 422'd. */}
                                                    {targets.length > 0 && (
                                                        <>
                                                            <button
                                                                type="button"
                                                                onClick={() => onPick?.(item)}
                                                                className="inline-flex items-center h-8 px-3 rounded-[7px] bg-surface-inset border border-border text-fg-muted text-xs font-semibold hover:bg-row-hover hover:text-fg transition"
                                                                title="Pick a poster to apply now"
                                                            >
                                                                Match
                                                            </button>
                                                            <IconButton
                                                                icon="block"
                                                                size="small"
                                                                variant="ghost"
                                                                disabled={busyId === targets[0].id}
                                                                aria-label={
                                                                    targets.length > 1
                                                                        ? 'Ignore — choose what to hide'
                                                                        : 'Ignore this item'
                                                                }
                                                                title={
                                                                    targets.length > 1
                                                                        ? 'Ignore — pick the whole show or one season'
                                                                        : 'Ignore — stop showing this item'
                                                                }
                                                                onClick={() =>
                                                                    targets.length > 1
                                                                        ? setIgnorePick({
                                                                              item,
                                                                              targets,
                                                                          })
                                                                        : handleIgnore(
                                                                              item,
                                                                              targets
                                                                          )
                                                                }
                                                            />
                                                        </>
                                                    )}
                                                </div>
                                            </td>
                                        </tr>
                                    );
                                })}
                            </tbody>
                        </table>
                    </div>
                </section>
            )}
            {ignorePick && (
                <IgnoreTargetsModal
                    item={ignorePick.item}
                    targets={ignorePick.targets}
                    busy={busyId != null}
                    onClose={() => setIgnorePick(null)}
                    onIgnore={list => handleIgnore(ignorePick.item, list)}
                />
            )}
            {filtered.length > 0 && pageCount > 1 && (
                <div className="flex items-center justify-center gap-3 text-sm text-fg-muted">
                    <IconButton
                        icon="chevron_left"
                        variant="ghost"
                        aria-label="Previous page"
                        disabled={safePage === 0}
                        onClick={() => setPage(p => Math.max(0, p - 1))}
                    />
                    <span>
                        Page {safePage + 1} / {pageCount} ({filtered.length} items)
                    </span>
                    <IconButton
                        icon="chevron_right"
                        variant="ghost"
                        aria-label="Next page"
                        disabled={safePage >= pageCount - 1}
                        onClick={() => setPage(p => Math.min(pageCount - 1, p + 1))}
                    />
                </div>
            )}

            <div className="flex items-center gap-3 px-4 py-3 rounded-xl border border-dashed border-border">
                <span
                    className="material-symbols-outlined text-fg-subtle text-[18px] shrink-0"
                    aria-hidden="true"
                >
                    info
                </span>
                <span className="text-dense text-fg-subtle">
                    Matched artwork can come from <span className="text-accent">GDrive</span>,{' '}
                    <span className="text-success">local assets</span>, or be built in{' '}
                    <span className="text-source-cl2k">CL2K</span> /{' '}
                    <span className="text-warning">MM2K</span> — every match records the source
                    style and the user it came from.
                </span>
            </div>
        </div>
    );
};

const STATUS_VIEWS = [
    { key: 'unmatched', label: 'Unmatched' },
    { key: 'review', label: 'Needs Review' },
    { key: 'locked', label: 'Locked' },
    { key: 'ignored', label: 'Ignored' },
];

/** Colour for a 0–1 confidence score. */
const confidenceTone = c => {
    if (c == null) return 'text-fg-subtle';
    if (c >= 0.9) return 'text-success';
    if (c >= 0.7) return 'text-warning';
    return 'text-error';
};

const kindOf = row => (row.asset_type === 'collection' ? 'collection' : 'media');

// Column value-extractors for the review / locked / ignored poster table.
const REVIEW_SORT = {
    title: r => r.title,
    type: r => TYPE_LABELS[r.type] || TYPE_LABELS[r.asset_type] || r.type,
    year: r => r.year,
    instance: r => r.instance_name,
    confidence: r => r.match_confidence,
};

/**
 * Flat table for the Needs-Review and Ignored tabs. Shows the match
 * confidence + reason the backend now records, plus per-row actions:
 * review → Approve / Ignore, ignored → Restore.
 */
const MatchReviewList = ({ rows, mode, someHidden, onRefresh, onPick }) => {
    const toast = useToast();
    const [query, setQuery] = useState('');
    const [busyId, setBusyId] = useState(null);
    const [sort, setSort] = useState({ key: null, dir: 'asc' });
    const onSort = key => setSort(s => nextSort(s, key));

    const filtered = useMemo(() => {
        const q = query.trim().toLowerCase();
        return rows.filter(r => nameIncludes(r, q));
    }, [rows, query]);

    const sorted = useMemo(() => sortRows(filtered, sort, REVIEW_SORT), [filtered, sort]);

    const act = async (fn, row, successMsg) => {
        setBusyId(row.id);
        try {
            await fn();
            toast.success(successMsg);
            onRefresh();
        } catch {
            toast.error('Action failed');
        } finally {
            setBusyId(null);
        }
    };

    /** Restore every media_cache row a grouped entry covers — an ignored series
     *  is one display row over N of them, as on the Unmatched tab. */
    const restore = async row => {
        const targets = rowTargets(row);
        if (!targets.length) return;
        setBusyId(row.id);
        try {
            const results = await Promise.allSettled(
                targets.map(t =>
                    postersAPI.setMatchIgnored(t.id, { kind: kindOf(row), ignored: false })
                )
            );
            const failed = results.filter(r => r.status === 'rejected').length;
            if (!failed) toast.success('Restored');
            else if (failed === results.length) toast.error('Action failed');
            else toast.error(`Restored ${results.length - failed} of ${results.length}`);
            onRefresh();
        } finally {
            setBusyId(null);
        }
    };

    if (rows.length === 0) {
        const inShown = someHidden ? ' in the types shown' : '';
        let emptyMsg;
        if (mode === 'review') {
            emptyMsg = someHidden
                ? 'Nothing to review in the types shown.'
                : 'Nothing to review — every match is confident.';
        } else if (mode === 'locked') {
            emptyMsg = `No locked items${inShown}. Approving a match or applying a poster manually locks it here.`;
        } else {
            emptyMsg = `No ignored items${inShown}. Dismiss a row from Unmatched or Needs Review to park it here.`;
        }
        return <p className="text-sm text-fg-muted">{emptyMsg}</p>;
    }

    return (
        <div className="flex flex-col gap-3">
            <input
                type="text"
                value={query}
                onChange={e => setQuery(e.target.value)}
                placeholder="Search title…"
                aria-label="Search titles"
                className="px-3 py-2 bg-input border border-border rounded-md text-fg text-sm self-start"
                style={{ minWidth: '14rem' }}
            />
            {filtered.length === 0 ? (
                <p className="text-sm text-fg-subtle">No matches.</p>
            ) : (
                <div className="overflow-x-auto rounded-lg border border-border">
                    <table className="w-full text-sm">
                        <thead>
                            <tr className="bg-surface-alt text-fg-muted text-left">
                                <SortHeader
                                    label="Title"
                                    sortKey="title"
                                    sort={sort}
                                    onSort={onSort}
                                />
                                <SortHeader
                                    label="Type"
                                    sortKey="type"
                                    sort={sort}
                                    onSort={onSort}
                                />
                                <SortHeader
                                    label="Year"
                                    sortKey="year"
                                    sort={sort}
                                    onSort={onSort}
                                />
                                <SortHeader
                                    label="Instance"
                                    sortKey="instance"
                                    sort={sort}
                                    onSort={onSort}
                                />
                                <SortHeader
                                    label="Confidence"
                                    sortKey="confidence"
                                    sort={sort}
                                    onSort={onSort}
                                />
                                <th className="px-3 py-2 font-medium">Why</th>
                                <th className="px-3 py-2 font-medium text-right">Actions</th>
                            </tr>
                        </thead>
                        <tbody className="divide-y divide-border">
                            {sorted.map((item, idx) => (
                                <tr
                                    key={
                                        item.targets?.length
                                            ? item.targets.map(t => t.id).join('.')
                                            : `${item.id ?? idx}`
                                    }
                                    className="bg-surface hover:bg-surface-alt align-top"
                                >
                                    <td className="px-3 py-2 text-fg">
                                        <Link
                                            to={`/poster/search/assets?q=${encodeURIComponent(item.title || '')}`}
                                            className="hover:text-accent hover:underline"
                                            title="Search synced posters for this title"
                                        >
                                            {item.title}
                                        </Link>
                                        {item.parent_title && (
                                            <span className="text-fg-muted">
                                                {' '}
                                                by {item.parent_title}
                                            </span>
                                        )}
                                        {item.targets?.length > 0 && (
                                            // Any grouped series row, including a one-target one —
                                            // a show with only S01 ignored must not read as the
                                            // whole show. Only series get `targets`, so movies and
                                            // collections skip the chips entirely.
                                            <div className="mt-1">
                                                <MissingPosterChips item={item} />
                                            </div>
                                        )}
                                    </td>
                                    <td className="px-3 py-2 text-fg-muted">
                                        {TYPE_LABELS[item.type] ||
                                            TYPE_LABELS[item.asset_type] ||
                                            item.type ||
                                            '—'}
                                    </td>
                                    <td className="px-3 py-2 text-fg-muted">{item.year || '—'}</td>
                                    <td className="px-3 py-2 text-fg-muted">
                                        {item.instance_name || '—'}
                                    </td>
                                    <td className="px-3 py-2">
                                        {item.match_confidence != null ? (
                                            <span
                                                className={`font-semibold ${confidenceTone(item.match_confidence)}`}
                                            >
                                                {Math.round(item.match_confidence * 100)}%
                                            </span>
                                        ) : (
                                            <span className="text-fg-subtle">—</span>
                                        )}
                                    </td>
                                    <td className="px-3 py-2 text-fg-muted max-w-md">
                                        <span>{item.match_reason || '—'}</span>
                                        {item.conflicts?.length > 1 && (
                                            <span className="block text-xs text-warning mt-1">
                                                {item.conflicts.length} competing posters
                                            </span>
                                        )}
                                    </td>
                                    <td className="px-3 py-2 text-right whitespace-nowrap">
                                        {mode === 'review' ? (
                                            <>
                                                <IconButton
                                                    icon="wallpaper"
                                                    size="small"
                                                    variant="ghost"
                                                    aria-label="Choose a poster"
                                                    title="Choose a poster to apply"
                                                    onClick={() => onPick?.(item)}
                                                />
                                                <IconButton
                                                    icon="check_circle"
                                                    size="small"
                                                    variant="ghost"
                                                    disabled={busyId === item.id}
                                                    aria-label="Approve match"
                                                    title="Approve — mark as confidently matched"
                                                    onClick={() =>
                                                        act(
                                                            () =>
                                                                postersAPI.approveMatch(item.id, {
                                                                    kind: kindOf(item),
                                                                }),
                                                            item,
                                                            'Match approved'
                                                        )
                                                    }
                                                />
                                                <IconButton
                                                    icon="block"
                                                    size="small"
                                                    variant="ghost"
                                                    disabled={busyId === item.id}
                                                    aria-label="Ignore"
                                                    title="Ignore — hide from these lists"
                                                    onClick={() =>
                                                        act(
                                                            () =>
                                                                postersAPI.setMatchIgnored(
                                                                    item.id,
                                                                    {
                                                                        kind: kindOf(item),
                                                                        ignored: true,
                                                                    }
                                                                ),
                                                            item,
                                                            'Item ignored'
                                                        )
                                                    }
                                                />
                                            </>
                                        ) : mode === 'locked' ? (
                                            <IconButton
                                                icon="lock_open"
                                                size="small"
                                                variant="ghost"
                                                disabled={busyId === item.id}
                                                aria-label="Unlock"
                                                title="Unlock — re-open for review so the matcher can recompute it"
                                                onClick={() =>
                                                    act(
                                                        () =>
                                                            postersAPI.unlockMatch(item.id, {
                                                                kind: kindOf(item),
                                                            }),
                                                        item,
                                                        'Match unlocked'
                                                    )
                                                }
                                            />
                                        ) : (
                                            <IconButton
                                                icon="undo"
                                                size="small"
                                                variant="ghost"
                                                disabled={busyId === item.id}
                                                aria-label="Restore"
                                                title="Restore — return to its normal list"
                                                onClick={() => restore(item)}
                                            />
                                        )}
                                    </td>
                                </tr>
                            ))}
                        </tbody>
                    </table>
                </div>
            )}
        </div>
    );
};

/**
 * "Additional artwork" view: per-type coverage cards (logo/background/square
 * art) styled like the poster summary cards, plus a per-item table of media
 * still missing the selected artwork type. Per-item actions: copy a request,
 * ignore (per-type, "not needed"), and a link to the Asset Renamerr module.
 */
const ARTWORK_PAGE_SIZE = 50;
// Which per-media list each status tab reads, and which type-array on a row
// carries the artwork types relevant to that tab.
const ARTWORK_STATUS = {
    unmatched: { listKey: 'unmatched', typesKey: 'missing' },
    review: { listKey: 'needs_review', typesKey: 'failed' },
    locked: { listKey: 'locked', typesKey: 'locked' },
    ignored: { listKey: 'ignored', typesKey: 'ignored_types' },
};

// Subtle checkerboard so a transparent logo/squareart thumbnail reads as
// transparent (not a flat dark block) in the picker — mirrors the Asset Search
// page's artwork rendering.
const ARTWORK_TRANSPARENCY_BG = {
    backgroundImage:
        'linear-gradient(45deg, var(--color-surface-alt) 25%, transparent 25%), ' +
        'linear-gradient(-45deg, var(--color-surface-alt) 25%, transparent 25%), ' +
        'linear-gradient(45deg, transparent 75%, var(--color-surface-alt) 75%), ' +
        'linear-gradient(-45deg, transparent 75%, var(--color-surface-alt) 75%)',
    backgroundSize: '16px 16px',
    backgroundPosition: '0 0, 0 8px, 8px -8px, -8px 0px',
};

/** Chip listing the artwork type(s) a media row is missing/failed/ignored. */
const MISSING_CHIP_COLOR = key => {
    if (key === 'poster') return 'bg-warning/15 text-warning';
    if (key === 'background') return 'bg-accent/12 text-accent';
    return 'bg-surface-inset text-fg-data';
};

const MissingChips = ({ typeKeys, reasons }) => {
    if (!typeKeys?.length) return <span className="text-fg-subtle">—</span>;
    return (
        <span className="flex flex-wrap gap-1.5">
            {typeKeys.map(tk => {
                const meta = ARTWORK_TYPES.find(a => a.key === tk);
                const reason = reasons?.[tk];
                return (
                    <span
                        key={tk}
                        title={reason || undefined}
                        className={`inline-flex items-center px-2 py-[3px] rounded-[5px] font-mono text-micro font-semibold uppercase whitespace-nowrap ${MISSING_CHIP_COLOR(tk)}`}
                    >
                        {meta?.label || tk}
                    </span>
                );
            })}
        </span>
    );
};

const ArtworkView = ({ data, status, isLoading, onRefresh, onPick }) => {
    const toast = useToast();
    // Artwork-type card filter: null = all types; otherwise restrict rows to
    // ones whose relevant type-array includes this artwork type.
    const [typeFilter, setTypeFilter] = useState(null);
    // Media-type tab (All / Movies / Series), mirroring the poster list.
    const [mediaTypeKey, setMediaTypeKey] = useState('all');
    const [query, setQuery] = useState('');
    const [page, setPage] = useState(0);
    const [busyKey, setBusyKey] = useState(null);
    const [sort, setSort] = useState({ key: null, dir: 'asc' });
    const onSort = key => {
        setSort(s => nextSort(s, key));
        setPage(0);
    };

    const types = useMemo(() => data?.data?.types || {}, [data]);
    const media = useMemo(() => data?.data?.media || {}, [data]);

    const cfg = ARTWORK_STATUS[status] || ARTWORK_STATUS.unmatched;
    const baseRows = useMemo(() => media[cfg.listKey] || [], [media, cfg.listKey]);

    // Only show media-type tabs that are actually present in the current list.
    const mediaTabs = useMemo(() => {
        const tabs = [{ key: 'all', label: 'All' }];
        if (baseRows.some(r => r.asset_type === 'movie'))
            tabs.push({ key: 'movie', label: 'Movies' });
        if (baseRows.some(r => r.asset_type === 'show'))
            tabs.push({ key: 'show', label: 'Series' });
        return tabs;
    }, [baseRows]);

    const filtered = useMemo(() => {
        const q = query.trim().toLowerCase();
        return baseRows.filter(
            r =>
                (mediaTypeKey === 'all' || r.asset_type === mediaTypeKey) &&
                (!typeFilter || (r[cfg.typesKey] || []).includes(typeFilter)) &&
                (!q || (r.title || '').toLowerCase().includes(q))
        );
    }, [baseRows, mediaTypeKey, typeFilter, cfg.typesKey, query]);

    // Column value-extractors. Type mirrors the rendered label; the dynamic
    // missing/failed/not-needed column sorts by how many artwork types apply.
    const accessors = useMemo(
        () => ({
            title: r => r.title,
            type: r =>
                r.asset_type === 'show'
                    ? r.season_number != null
                        ? 'Season'
                        : 'Series'
                    : TYPE_LABELS[r.asset_type] || r.asset_type,
            year: r => r.year,
            missing: r => (r[cfg.typesKey] || []).length,
            instance: r => r.instance_name,
        }),
        [cfg.typesKey]
    );

    const sorted = useMemo(() => sortRows(filtered, sort, accessors), [filtered, sort, accessors]);

    // Reset to page 0 whenever the result set changes underneath us.
    const pageCount = Math.max(1, Math.ceil(sorted.length / ARTWORK_PAGE_SIZE));
    const safePage = Math.min(page, pageCount - 1);
    const visible = sorted.slice(
        safePage * ARTWORK_PAGE_SIZE,
        safePage * ARTWORK_PAGE_SIZE + ARTWORK_PAGE_SIZE
    );

    const copyRequest = async item => {
        const type = item.asset_type === 'movie' ? 'movie' : 'series';
        const built = buildPosterRequestText(item, type);
        if (!built) {
            toast.error('No external ID to build a request');
            return;
        }
        const ok = await copyText(built.text);
        toast[ok ? 'success' : 'error'](ok ? 'Request copied' : 'Copy failed');
    };

    // Ignore / restore every artwork type currently shown for this row (the
    // ones in its relevant type-array), so the per-media row acts as a unit.
    const setIgnored = async (item, ignored) => {
        const targetTypes = item[cfg.typesKey] || [];
        if (!targetTypes.length) return;
        setBusyKey(item.id);
        try {
            await Promise.all(
                targetTypes.map(tk =>
                    postersAPI.ignoreArtwork(item.id, tk, {
                        kind: item.asset_type === 'collection' ? 'collection' : 'media',
                        ignored,
                    })
                )
            );
            toast.success(ignored ? 'Marked not needed' : 'Restored');
            onRefresh();
        } catch {
            toast.error('Action failed');
        } finally {
            setBusyKey(null);
        }
    };

    // Unlock every locked artwork type on this row so the matcher is free to
    // re-resolve it on the next run (the per-type counterpart of poster unlock).
    const unlockRow = async item => {
        const targetTypes = item.locked || [];
        if (!targetTypes.length) return;
        setBusyKey(item.id);
        try {
            await Promise.all(
                targetTypes.map(tk =>
                    postersAPI.unlockArtwork(item.id, tk, {
                        kind: item.asset_type === 'collection' ? 'collection' : 'media',
                    })
                )
            );
            toast.success('Unlocked — the matcher will re-resolve it on the next run');
            onRefresh();
        } catch {
            toast.error('Failed to unlock');
        } finally {
            setBusyKey(null);
        }
    };

    if (isLoading) return <Spinner size="large" text="Loading artwork coverage..." center />;

    const isIgnoredTab = status === 'ignored';
    const isReviewTab = status === 'review';
    const isLockedTab = status === 'locked';
    const missingColLabel = isIgnoredTab
        ? 'Not needed'
        : isReviewTab
          ? 'Failed'
          : isLockedTab
            ? 'Locked'
            : 'Missing';

    return (
        <div className="flex flex-col gap-4">
            {/* Per-type coverage cards — also act as a filter on the per-media list */}
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                {/* Only render cards for types present in the response — a
                    deselected asset type (e.g. squareart) is omitted entirely. */}
                {ARTWORK_TYPES.filter(({ key }) => types[key]).map(({ key, label, icon }) => {
                    const t = types[key] || {};
                    const isActive = typeFilter === key;
                    return (
                        <button
                            key={key}
                            type="button"
                            aria-pressed={isActive}
                            onClick={() => {
                                setTypeFilter(isActive ? null : key);
                                setPage(0);
                            }}
                            title={
                                isActive
                                    ? 'Showing only items missing this — click to clear'
                                    : 'Filter the list to items missing this'
                            }
                            className={`text-left p-4 rounded-lg border transition-colors ${
                                isActive
                                    ? 'bg-surface border-primary ring-1 ring-primary/40'
                                    : 'bg-surface border-border hover:border-primary/50'
                            }`}
                        >
                            <p className="text-sm text-fg-muted flex items-center gap-1.5">
                                <span className="text-base leading-none">{icon}</span>
                                {label}
                            </p>
                            <p className="text-2xl font-bold text-warning">{t.missing ?? 0}</p>
                            <Coverage row={t} />
                        </button>
                    );
                })}
            </div>

            <div className="flex items-center gap-3 flex-wrap">
                <SegmentedControl
                    ariaLabel="Media type"
                    options={mediaTabs.map(t => ({ value: t.key, label: t.label }))}
                    value={mediaTypeKey}
                    onChange={key => {
                        setMediaTypeKey(key);
                        setPage(0);
                    }}
                />
                <span className="font-mono text-meta px-2 py-0.5 rounded-full bg-warning/15 text-warning">
                    {filtered.length}
                </span>
                {typeFilter && (
                    <button
                        type="button"
                        onClick={() => setTypeFilter(null)}
                        className="inline-flex items-center min-h-11 text-xs text-fg-muted hover:text-fg underline"
                    >
                        Clear {ARTWORK_TYPES.find(a => a.key === typeFilter)?.label} filter
                    </button>
                )}
                <div className="flex-1 min-w-[14rem] flex items-center gap-2 h-10 px-3 rounded-lg bg-surface border border-border focus-within:border-primary transition-colors">
                    <span
                        className="material-symbols-outlined text-fg-subtle text-[16px] shrink-0"
                        aria-hidden="true"
                    >
                        search
                    </span>
                    <input
                        type="text"
                        value={query}
                        onChange={e => {
                            setQuery(e.target.value);
                            setPage(0);
                        }}
                        placeholder="Search title…"
                        aria-label="Search titles"
                        className="flex-1 min-w-0 bg-transparent border-0 outline-none text-sm text-fg placeholder:text-fg-subtle"
                    />
                </div>
            </div>

            {filtered.length === 0 ? (
                <p className="text-sm text-fg-muted">
                    {isIgnoredTab
                        ? 'Nothing marked “not needed”.'
                        : status === 'review'
                          ? 'Nothing to review — no failed artwork applies.'
                          : 'No media missing additional artwork.'}
                </p>
            ) : (
                <>
                    <section
                        className="bg-surface border border-border rounded-xl overflow-hidden"
                        style={{ boxShadow: '0 2px 16px -8px rgba(0,0,0,.6)' }}
                    >
                        <div className="overflow-x-auto">
                            <table className="w-full text-sm">
                                <thead>
                                    <tr className="border-b border-border">
                                        <SortHeader
                                            label="Title"
                                            sortKey="title"
                                            sort={sort}
                                            onSort={onSort}
                                            mono
                                        />
                                        <SortHeader
                                            label="Type"
                                            sortKey="type"
                                            sort={sort}
                                            onSort={onSort}
                                            mono
                                        />
                                        <SortHeader
                                            label="Year"
                                            sortKey="year"
                                            sort={sort}
                                            onSort={onSort}
                                            mono
                                        />
                                        <SortHeader
                                            label={missingColLabel}
                                            sortKey="missing"
                                            sort={sort}
                                            onSort={onSort}
                                            mono
                                        />
                                        {isReviewTab && (
                                            <th className="px-4 py-2.5 text-left eyebrow">Why</th>
                                        )}
                                        <SortHeader
                                            label="Instance"
                                            sortKey="instance"
                                            sort={sort}
                                            onSort={onSort}
                                            mono
                                        />
                                        <th className="px-4 py-2.5 text-left eyebrow">TMDB</th>
                                        <th className="px-4 py-2.5 text-left eyebrow">IMDB</th>
                                        <th className="px-4 py-2.5 text-left eyebrow">TVDB</th>
                                        <th className="px-4 py-2.5 text-right eyebrow">Actions</th>
                                    </tr>
                                </thead>
                                <tbody>
                                    {visible.map((item, idx) => (
                                        <tr
                                            key={`${item.id ?? idx}`}
                                            className="border-b border-border-light last:border-0 hover:bg-row-hover transition-colors align-top"
                                        >
                                            <td className="px-4 py-2.5 text-fg">
                                                <Link
                                                    to={`/poster/search/assets?q=${encodeURIComponent(item.title || '')}&image_type=${typeFilter || 'artwork'}`}
                                                    className="hover:text-accent hover:underline"
                                                    title="Search synced assets for this title"
                                                >
                                                    {item.title}
                                                </Link>
                                                {item.season_number != null && (
                                                    <span className="ml-2 text-xs text-fg-subtle">
                                                        {item.season_number === 0
                                                            ? 'Specials'
                                                            : `S${String(item.season_number).padStart(2, '0')}`}
                                                    </span>
                                                )}
                                            </td>
                                            <td className="px-4 py-2.5 text-fg-muted">
                                                {item.asset_type === 'show'
                                                    ? item.season_number != null
                                                        ? 'Season'
                                                        : 'Series'
                                                    : TYPE_LABELS[item.asset_type] ||
                                                      item.asset_type ||
                                                      '—'}
                                            </td>
                                            <td className="px-4 py-2.5 text-fg-muted">
                                                {item.year || '—'}
                                            </td>
                                            <td className="px-4 py-2.5">
                                                <MissingChips
                                                    typeKeys={item[cfg.typesKey]}
                                                    reasons={item.reasons}
                                                />
                                            </td>
                                            {isReviewTab && (
                                                <td className="px-4 py-2.5 text-fg-muted max-w-xs">
                                                    {(() => {
                                                        const reasons = item.reasons || {};
                                                        const uniq = [
                                                            ...new Set(
                                                                (item.failed || [])
                                                                    .map(t => reasons[t])
                                                                    .filter(Boolean)
                                                            ),
                                                        ];
                                                        return uniq.length ? (
                                                            <span title={uniq.join(' • ')}>
                                                                {uniq.join('; ')}
                                                            </span>
                                                        ) : (
                                                            <span className="text-fg-subtle">
                                                                No detail recorded
                                                            </span>
                                                        );
                                                    })()}
                                                </td>
                                            )}
                                            <td className="px-4 py-2.5 text-fg-muted">
                                                {item.instance_name || '—'}
                                            </td>
                                            <td className="px-4 py-2.5 text-fg-subtle font-mono text-xs">
                                                {formatId(item.tmdb_id) || '—'}
                                            </td>
                                            <td className="px-4 py-2.5 text-fg-subtle font-mono text-xs">
                                                {formatId(item.imdb_id) || '—'}
                                            </td>
                                            <td className="px-4 py-2.5 text-fg-subtle font-mono text-xs">
                                                {formatId(item.tvdb_id) || '—'}
                                            </td>
                                            <td className="px-4 py-2.5 text-right whitespace-nowrap">
                                                {!isIgnoredTab &&
                                                    (() => {
                                                        // Build the missing artwork in CL2K (develop
                                                        // only — null on main). Opens the maker on the
                                                        // tab for this artwork type.
                                                        const cl2k = rowActionFor?.(
                                                            { ...item, _type: item.asset_type },
                                                            (item[cfg.typesKey] || [])[0]
                                                        );
                                                        return cl2k ? (
                                                            <IconButton
                                                                as={Link}
                                                                to={cl2k.to}
                                                                icon={cl2k.icon}
                                                                size="small"
                                                                variant="ghost"
                                                                textClass="text-source-cl2k"
                                                                aria-label={cl2k.ariaLabel}
                                                                title={cl2k.title}
                                                            />
                                                        ) : null;
                                                    })()}
                                                {!isIgnoredTab && (
                                                    <IconButton
                                                        icon="wallpaper"
                                                        size="small"
                                                        variant="ghost"
                                                        aria-label="Choose artwork"
                                                        title={
                                                            isLockedTab
                                                                ? 'Re-pick — choose a different artwork file'
                                                                : 'Choose an artwork file to apply'
                                                        }
                                                        onClick={() =>
                                                            onPick?.(item, item[cfg.typesKey] || [])
                                                        }
                                                    />
                                                )}
                                                <IconButton
                                                    icon="content_copy"
                                                    size="small"
                                                    variant="ghost"
                                                    aria-label="Copy request"
                                                    title="Copy a request for this artwork"
                                                    onClick={() => copyRequest(item)}
                                                />
                                                {isIgnoredTab ? (
                                                    <IconButton
                                                        icon="undo"
                                                        size="small"
                                                        variant="ghost"
                                                        disabled={busyKey === item.id}
                                                        aria-label="Restore"
                                                        title="Restore — track this artwork again"
                                                        onClick={() => setIgnored(item, false)}
                                                    />
                                                ) : isLockedTab ? (
                                                    <IconButton
                                                        icon="lock_open"
                                                        size="small"
                                                        variant="ghost"
                                                        disabled={busyKey === item.id}
                                                        aria-label="Unlock"
                                                        title="Unlock — let the matcher re-resolve this artwork on the next run"
                                                        onClick={() => unlockRow(item)}
                                                    />
                                                ) : (
                                                    <IconButton
                                                        icon="block"
                                                        size="small"
                                                        variant="ghost"
                                                        disabled={busyKey === item.id}
                                                        aria-label="Not needed"
                                                        title="Not needed — stop tracking the missing artwork for this item"
                                                        onClick={() => setIgnored(item, true)}
                                                    />
                                                )}
                                            </td>
                                        </tr>
                                    ))}
                                </tbody>
                            </table>
                        </div>
                    </section>

                    {pageCount > 1 && (
                        <div className="flex items-center justify-center gap-3 text-sm text-fg-muted">
                            <IconButton
                                icon="chevron_left"
                                variant="ghost"
                                aria-label="Previous page"
                                disabled={safePage === 0}
                                onClick={() => setPage(p => Math.max(0, p - 1))}
                            />
                            <span>
                                Page {safePage + 1} / {pageCount} ({filtered.length} items)
                            </span>
                            <IconButton
                                icon="chevron_right"
                                variant="ghost"
                                aria-label="Next page"
                                disabled={safePage >= pageCount - 1}
                                onClick={() => setPage(p => Math.min(pageCount - 1, p + 1))}
                            />
                        </div>
                    )}
                </>
            )}
        </div>
    );
};

/** One selectable poster thumbnail in the picker. */
const PickerThumb = ({ cand, busy, square, onApply }) => {
    const [failed, setFailed] = useState(false);
    return (
        <button
            type="button"
            disabled={busy}
            onClick={() => onApply(cand.poster_id)}
            title={cand.would_match ? 'Would match' : cand.reason}
            className={`group relative rounded-lg overflow-hidden border text-left ${
                cand.would_match ? 'border-success/60' : 'border-border'
            } hover:border-primary disabled:opacity-50`}
        >
            <div
                className="bg-input flex items-center justify-center"
                style={{ aspectRatio: square ? '1 / 1' : '2 / 3' }}
            >
                {failed ? (
                    <span className="material-symbols-outlined text-fg-subtle text-3xl">
                        broken_image
                    </span>
                ) : (
                    <img
                        src={postersAPI.getThumbnailUrl(cand.poster_id, 200)}
                        alt={cand.title || `#${cand.poster_id}`}
                        loading="lazy"
                        className="object-cover w-full h-full"
                        onError={() => setFailed(true)}
                    />
                )}
            </div>
            <div className="px-2 py-1">
                {/* A cover's folder is its album, so covers of two artists would read the same */}
                <p className="text-xs text-fg-muted truncate">
                    {cand.parent_title || cand.style || cand.owner || '—'}
                </p>
                {cand.season_number != null && (
                    <p className="text-micro text-fg-subtle">Season {cand.season_number}</p>
                )}
            </div>
            <span className="pointer-events-none absolute inset-0 flex items-center justify-center bg-primary opacity-0 group-hover:opacity-100 transition-opacity">
                <span className="material-symbols-outlined text-on-color">check</span>
            </span>
        </button>
    );
};

/** Modal that fetches candidate posters for a media row and applies the chosen one. */
const PosterPickerModal = ({ item, onClose, onApplied }) => {
    const toast = useToast();
    const kind = item.asset_type === 'collection' ? 'collection' : 'media';
    const targets = useMemo(() => rowTargets(item), [item]);
    const [targetIdx, setTargetIdx] = useState(0);
    // Fall back rather than go target-less if the index outlives its list.
    const target = targets[targetIdx] || targets[0] || null;
    const targetId = target?.id ?? null;
    // Tagged with the target it loaded for, so switching shows the loading state
    // without a synchronous setState in the effect — as ArtworkPickerModal does.
    const [result, setResult] = useState({ targetId: undefined, list: null });
    const [busy, setBusy] = useState(null);

    useEffect(() => {
        if (targetId == null) return undefined;
        let alive = true;
        postersAPI
            .fetchMatchCandidates(targetId, { kind })
            .then(r => alive && setResult({ targetId, list: r?.data?.candidates || [] }))
            // failed must stay distinct from an empty list — reporting a failed
            // request as "nothing in your cache" blames the wrong thing.
            .catch(() => alive && setResult({ targetId, list: [], failed: true }));
        return () => {
            alive = false;
        };
    }, [targetId, kind]);

    const loaded = result.targetId === targetId;
    const candidates = targetId == null ? [] : loaded ? result.list : null;
    const loadFailed = loaded && Boolean(result.failed);

    const apply = async posterId => {
        if (targetId == null) return;
        setBusy(posterId);
        try {
            const res = await postersAPI.applyMatch(targetId, posterId, { kind });
            // Prefer the backend's precise outcome ("Poster applied to Plex" /
            // "Poster copied to assets directory (Kometa will apply)") so the
            // user sees which Apply Method path ran; fall back to a generic msg.
            toast.success(
                res?.message ||
                    (res?.data?.applied
                        ? 'Poster applied'
                        : 'Match recorded — applies on the next poster_renamerr run')
            );
            onApplied?.();
            onClose();
        } catch {
            toast.error('Failed to apply poster');
            setBusy(null);
        }
    };

    return (
        <Modal isOpen onClose={onClose} size="large">
            <Modal.Header>
                Choose a poster — {item.title}
                {item.parent_title ? ` by ${item.parent_title}` : ''}
                {item.year ? ` (${item.year})` : ''}
                {target?.season_number != null ? ` · Season ${target.season_number}` : ''}
            </Modal.Header>
            <Modal.Body>
                <p className="text-xs text-fg-subtle mb-3">
                    Applying follows Poster Renamerr&apos;s <strong>Apply Method</strong>: with{' '}
                    <strong>Plex</strong> the poster is uploaded straight to Plex (for instances
                    you&apos;ve opted in); with <strong>Kometa</strong> it&apos;s copied into your
                    assets directory for Kometa to apply. The match is saved &amp; locked either
                    way.
                </p>
                {targets.length > 1 && (
                    // Candidates are filtered to the row's exact season server-side,
                    // so each missing season needs its own fetch to be matchable.
                    <div className="flex flex-wrap items-center gap-2 mb-3">
                        {targets.map((t, i) => (
                            <button
                                key={t.id}
                                type="button"
                                onClick={() => {
                                    // Same-tab click must no-op — clearing result
                                    // without changing targetId hangs on "Searching…".
                                    if (i === targetIdx) return;
                                    setTargetIdx(i);
                                    setResult({ targetId: undefined, list: null });
                                }}
                                className={`touch-expand h-9 min-w-11 px-3 rounded-[7px] text-dense font-semibold transition-colors ${
                                    i === targetIdx
                                        ? 'bg-primary text-on-color'
                                        : 'bg-surface-inset text-fg-muted hover:text-fg'
                                }`}
                            >
                                {targetLabel(t)}
                            </button>
                        ))}
                    </div>
                )}
                {candidates === null ? (
                    <p className="text-sm">
                        <Spinner size="small" text="Searching for posters…" />
                    </p>
                ) : loadFailed ? (
                    <p className="text-sm text-error">
                        Couldn&apos;t load candidate posters — the request failed. Check the logs
                        and try again.
                    </p>
                ) : candidates.length === 0 ? (
                    <p className="text-sm text-fg-muted">
                        No candidate posters found in your cache for this title. The asset may not
                        exist in any synced source.
                    </p>
                ) : (
                    <div className="grid grid-cols-3 sm:grid-cols-4 md:grid-cols-6 gap-3">
                        {candidates.map(c => (
                            <PickerThumb
                                key={c.poster_id}
                                cand={c}
                                busy={busy != null}
                                square={item.asset_type === 'album'}
                                onApply={apply}
                            />
                        ))}
                    </div>
                )}
            </Modal.Body>
        </Modal>
    );
};

/**
 * Destructive "Reset" control for the active class. Resets CHUB's match
 * tracking to all-missing (posters: matched flag + metadata; artwork: applied
 * provenance) so the next module run repopulates it. Preserves user-curated
 * state (ignored / locked) and never deletes posters from disk or Plex.
 */
/** Candidate thumbnail for the artwork picker — object-contain on a
 *  transparency checkerboard so wide/transparent logos read correctly (the
 *  artwork counterpart of PickerThumb). */
const ArtworkPickerThumb = ({ cand, busy, onApply }) => {
    const [failed, setFailed] = useState(false);
    return (
        <button
            type="button"
            disabled={busy}
            onClick={() => onApply(cand.poster_id)}
            title={cand.would_match ? 'Would match' : cand.reason}
            className={`group relative rounded-lg overflow-hidden border text-left ${
                cand.would_match ? 'border-success/60' : 'border-border'
            } hover:border-primary disabled:opacity-50`}
        >
            <div
                className="flex items-center justify-center"
                style={{ aspectRatio: '3 / 2', ...ARTWORK_TRANSPARENCY_BG }}
            >
                {failed ? (
                    <span className="material-symbols-outlined text-fg-subtle text-3xl">
                        broken_image
                    </span>
                ) : (
                    <img
                        src={postersAPI.getThumbnailUrl(cand.poster_id, 200)}
                        alt={cand.title || `#${cand.poster_id}`}
                        loading="lazy"
                        className="object-contain w-full h-full p-2"
                        onError={() => setFailed(true)}
                    />
                )}
            </div>
            <div className="px-2 py-1">
                <p className="text-xs text-fg-muted truncate">{cand.style || cand.owner || '—'}</p>
                {cand.season_number != null && (
                    <p className="text-micro text-fg-subtle">Season {cand.season_number}</p>
                )}
            </div>
            <span className="pointer-events-none absolute inset-0 flex items-center justify-center bg-primary opacity-0 group-hover:opacity-100 transition-opacity">
                <span className="material-symbols-outlined text-on-color">check</span>
            </span>
        </button>
    );
};

const ARTWORK_TYPE_LABELS = { logo: 'Logo', background: 'Background', squareart: 'Square art' };

/** Modal that fetches candidate artwork files for one (media, image_type) and
 *  applies the chosen one. The artwork counterpart of PosterPickerModal. When a
 *  row lacks more than one type, an inline selector switches between them. */
const ArtworkPickerModal = ({ item, imageTypes, onClose, onApplied }) => {
    const toast = useToast();
    const kind = item.asset_type === 'collection' ? 'collection' : 'media';
    // The types this row can pick (its missing/failed/locked set); fall back to
    // all three so the modal is always usable.
    const types = imageTypes?.length ? imageTypes : ['logo', 'background', 'squareart'];
    const [imageType, setImageType] = useState(types[0]);
    // Tag the fetched list with the type it was loaded for, so switching type
    // shows the loading state (candidates === null) without a synchronous
    // setState in the effect (react-hooks/set-state-in-effect).
    const [result, setResult] = useState({ type: null, list: null });
    const [busy, setBusy] = useState(null);

    useEffect(() => {
        let alive = true;
        postersAPI
            .fetchArtworkCandidates(item.id, imageType, { kind })
            .then(r => alive && setResult({ type: imageType, list: r?.data?.candidates || [] }))
            // failed must stay distinct from an empty list — see PosterPickerModal.
            .catch(() => alive && setResult({ type: imageType, list: [], failed: true }));
        return () => {
            alive = false;
        };
    }, [item.id, imageType, kind]);

    const candidates = result.type === imageType ? result.list : null;
    const loadFailed = result.type === imageType && Boolean(result.failed);

    const apply = async posterId => {
        setBusy(posterId);
        try {
            const res = await postersAPI.applyArtwork(item.id, imageType, posterId, { kind });
            toast.success(
                res?.message ||
                    (res?.data?.applied
                        ? 'Artwork applied'
                        : 'Artwork saved — applies on the next asset_renamerr run')
            );
            onApplied?.();
            onClose();
        } catch {
            toast.error('Failed to apply artwork');
            setBusy(null);
        }
    };

    const typeLabel = ARTWORK_TYPE_LABELS[imageType]?.toLowerCase() || imageType;

    return (
        <Modal isOpen onClose={onClose} size="large">
            <Modal.Header>
                Choose artwork — {item.title}
                {item.year ? ` (${item.year})` : ''}
                {item.season_number != null ? ` · Season ${item.season_number}` : ''}
            </Modal.Header>
            <Modal.Body>
                {types.length > 1 && (
                    <ChipGroup
                        single
                        size="sm"
                        className="mb-3"
                        ariaLabel="Artwork type"
                        options={types.map(t => ({ value: t, label: ARTWORK_TYPE_LABELS[t] || t }))}
                        isSelected={t => t === imageType}
                        onToggle={t => {
                            // Same-tab click must no-op — see PosterPickerModal.
                            if (t === imageType) return;
                            setImageType(t);
                            setResult({ type: null, list: null });
                        }}
                    />
                )}
                <p className="text-xs text-fg-subtle mb-3">
                    Applying follows Asset Renamerr&apos;s <strong>Apply Method</strong>: with{' '}
                    <strong>Plex</strong> the {typeLabel} is uploaded straight to Plex; with{' '}
                    <strong>Kometa</strong> it&apos;s copied into your assets directory. The pick is
                    saved &amp; locked either way.
                </p>
                {candidates === null ? (
                    <p className="text-sm">
                        <Spinner size="small" text="Searching for artwork…" />
                    </p>
                ) : loadFailed ? (
                    <p className="text-sm text-error">
                        Couldn&apos;t load candidate {typeLabel} files — the request failed. Check
                        the logs and try again.
                    </p>
                ) : candidates.length === 0 ? (
                    <p className="text-sm text-fg-muted">
                        No candidate {typeLabel} files found in your cache for this title.
                    </p>
                ) : (
                    <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 gap-3">
                        {candidates.map(c => (
                            <ArtworkPickerThumb
                                key={c.poster_id}
                                cand={c}
                                busy={busy != null}
                                onApply={apply}
                            />
                        ))}
                    </div>
                )}
            </Modal.Body>
        </Modal>
    );
};

const ResetControl = ({ assetClass, onComplete }) => {
    const toast = useToast();
    const [open, setOpen] = useState(false);
    const [busy, setBusy] = useState(false);
    const isArt = assetClass === 'art';
    const label = isArt ? 'Reset artwork coverage' : 'Reset poster matches';

    const doReset = async () => {
        setBusy(true);
        try {
            const res = isArt
                ? await systemAPI.resetArtworkMatches()
                : await systemAPI.resetPosterMatches();
            const n = isArt ? (res?.data?.deleted ?? 0) : (res?.data?.reset ?? 0);
            toast.success(
                isArt
                    ? `Artwork coverage reset — ${n} row(s) cleared`
                    : `Poster matches reset — ${n} item(s) returned to unmatched`
            );
            setOpen(false);
            onComplete?.();
        } catch {
            toast.error('Reset failed');
        } finally {
            setBusy(false);
        }
    };

    return (
        <>
            <Button
                variant="secondary"
                size="small"
                icon="restart_alt"
                onClick={() => setOpen(true)}
                title={`Reset the ${isArt ? 'additional-artwork' : 'poster'} figures to all-missing`}
            >
                {isArt ? 'Reset artwork' : 'Reset posters'}
            </Button>
            <Modal isOpen={open} onClose={() => !busy && setOpen(false)} size="small">
                <Modal.Header>{label}?</Modal.Header>
                <Modal.Body>
                    <div className="flex flex-col gap-3 text-sm text-fg-muted">
                        {isArt ? (
                            <p>
                                Clears all additional-artwork coverage (logos / backgrounds / square
                                art) back to all-missing. The next <strong>Asset Renamerr</strong>{' '}
                                run repopulates it. Your &ldquo;not needed&rdquo; (ignored) marks
                                are kept.
                            </p>
                        ) : (
                            <p>
                                Returns every matched poster to unmatched (media &amp; collections)
                                so the next <strong>Poster Renamerr</strong> run re-matches from
                                scratch. Your <strong>Ignored</strong> and <strong>Locked</strong>{' '}
                                items are kept.
                            </p>
                        )}
                        <p className="text-fg-subtle text-xs">
                            This only resets CHUB&apos;s tracking — it does not delete posters or
                            artwork from disk or Plex.
                        </p>
                    </div>
                </Modal.Body>
                <Modal.Footer align="right">
                    <Button variant="ghost" disabled={busy} onClick={() => setOpen(false)}>
                        Cancel
                    </Button>
                    <Button variant="danger" disabled={busy} onClick={doReset}>
                        {busy ? 'Resetting…' : label}
                    </Button>
                </Modal.Footer>
            </Modal>
        </>
    );
};

const UnmatchedAssetsPage = () => {
    useStreamToken(); // re-render thumbnails once the stream token is ready
    const {
        data,
        isLoading,
        error: detailsError,
        refresh,
    } = useApiData({
        apiFunction: postersAPI.fetchUnmatchedDetails,
        options: { showErrorToast: false },
    });

    // Matches are written by Poster Renamerr; this page only reports its last run
    const { data: runStates, error: runStatesError } = useApiData({
        apiFunction: modulesAPI.fetchRunStates,
        options: { showErrorToast: false },
    });
    const renamerrState = runStates?.data?.poster_renamerr;
    const lastMatch = renamerrState?.last_run || null;
    const renamerrRunning = renamerrState?.status === 'running';
    const summary = useMemo(() => data?.data?.summary || {}, [data]);
    const items = useMemo(() => data?.data?.unmatched || {}, [data]);
    const reviewRows = useMemo(() => data?.data?.needs_review || [], [data]);
    const ignoredRows = useMemo(() => data?.data?.ignored || [], [data]);
    const lockedRows = useMemo(() => data?.data?.locked || [], [data]);
    const presentTypes = data?.data?.types || [];
    const hiddenTypes = data?.data?.hidden_types || [];
    const typeChoice = useHiddenTypes(data?.data, refresh);
    const grandTotal = summary.grand_total || {};

    const [viewMode, setViewMode] = useState('unmatched');
    const [pickerItem, setPickerItem] = useState(null);
    // Artwork picker target: { item, types } — the row plus the artwork types it
    // can pick (missing / failed / locked for the active tab).
    const [artworkPicker, setArtworkPicker] = useState(null);
    // Primary segregation: posters (default) vs additional artwork.
    const [assetClass, setAssetClass] = useState('poster');

    // Artwork coverage is fetched eagerly (in parallel with the poster data) so
    // the "Additional artwork" count badge is populated on first page load,
    // not only after the user opens that view.
    const {
        data: artworkData,
        isLoading: artworkLoading,
        refresh: refreshArtwork,
    } = useApiData({
        apiFunction: postersAPI.fetchUnmatchedArtwork,
        options: { showErrorToast: false },
    });
    const artworkLoaded = !!artworkData;

    const artworkSummary = artworkData?.data?.summary || {};
    const artworkCounts = {
        unmatched: artworkSummary.missing || 0,
        review: artworkSummary.needs_review || 0,
        locked: artworkSummary.locked || 0,
        ignored: artworkSummary.ignored || 0,
    };

    const posterViewCounts = {
        unmatched: grandTotal.unmatched || 0,
        review: reviewRows.length,
        locked: lockedRows.length,
        ignored: ignoredRows.length,
    };
    const viewCounts = assetClass === 'art' ? artworkCounts : posterViewCounts;

    // Type filter shared between the clickable summary cards and the list tabs.
    const [posterTypeFilter, setPosterTypeFilter] = useState('all');

    // The carousel shows the 50 posters CHUB most recently matched/applied to
    // media (newest first by matched_at) — genuine match recency, not
    // poster_cache insertion order (which biased toward whichever owner was
    // processed last in the scan).
    const { data: recentPostersData, refresh: refreshRecent } = useApiData({
        apiFunction: useCallback(() => postersAPI.fetchRecentlyMatched(50), []),
        options: { showErrorToast: false },
    });
    const recentPosters = useMemo(() => recentPostersData?.data?.items || [], [recentPostersData]);

    // A reload keeps the page: what its parts hold, such as a choice just saved, must survive it.
    if (isLoading && !data)
        return <Spinner size="large" text="Loading unmatched assets..." center />;

    const summaryTypes = SUMMARY_TYPES.filter(
        t => summary[t.key] && (!t.optional || summary[t.key].total > 0)
    );
    const someHidden = hiddenTypes.length > 0;
    const hasData = SUMMARY_TYPES.some(t => summary[t.key]?.total > 0);
    const restHidden = !hasData && presentTypes.some(key => hiddenTypes.includes(key));
    // A type switched off takes its tab along, so the list must not stay on it.
    const filtered = SUMMARY_TYPES.filter(t => t.filter === posterTypeFilter);
    const isOff = filtered.length > 0 && filtered.every(t => hiddenTypes.includes(t.key));
    const typeFilter = isOff ? 'all' : posterTypeFilter;

    return (
        <div className="flex flex-col gap-5">
            <PageHeader
                title="Unmatched Assets"
                description="Library items missing a poster, a background or episode cards — match a source or request the artwork."
                actions={
                    grandTotal.total > 0 && (
                        <span className="font-mono text-xs text-fg-subtle whitespace-nowrap">
                            <span className="text-warning">{grandTotal.unmatched || 0}</span>{' '}
                            unmatched · {percentComplete(grandTotal)}% complete
                        </span>
                    )
                }
            />

            {recentPosters.length > 0 && (
                <RecentPosterReel posters={recentPosters} onRefresh={refreshRecent} />
            )}

            {/* Primary segregation: Posters (default) vs Additional artwork.
                Posters is what most users care about; artwork is one click away. */}
            <div className="flex items-center gap-3 flex-wrap">
                <SegmentedControl
                    ariaLabel="Asset class"
                    options={[
                        { key: 'poster', label: 'Posters', count: posterViewCounts.unmatched },
                        {
                            key: 'art',
                            label: 'Additional artwork',
                            count: artworkLoaded ? artworkCounts.unmatched : null,
                        },
                    ].map(c => ({
                        value: c.key,
                        label: (
                            <>
                                {c.label}
                                {c.count != null && (
                                    <span className="ml-1.5 font-mono text-xs">{c.count}</span>
                                )}
                            </>
                        ),
                    }))}
                    value={assetClass}
                    onChange={key => {
                        // Reset to the default status tab when switching class so a
                        // stale "review/locked" view doesn't carry over.
                        setViewMode('unmatched');
                        setAssetClass(key);
                    }}
                />
                <span className="text-xs text-fg-subtle">
                    {assetClass === 'art'
                        ? 'Asset renamer for logos, backgrounds and square art'
                        : 'The main artwork shown in Plex.'}
                </span>
                {/* Both resets are always available, independent of the active
                    tab — one zeroes poster coverage, the other artwork. */}
                <div className="ml-auto flex items-center gap-2">
                    <ResetControl
                        assetClass="poster"
                        onComplete={() => {
                            refresh();
                            refreshRecent();
                        }}
                    />
                    <ResetControl assetClass="art" onComplete={refreshArtwork} />
                </div>
            </div>

            {/* View switch: Unmatched / Needs Review / Ignored */}
            <ChipGroup
                single
                ariaLabel="Match status"
                options={STATUS_VIEWS.map(v => ({
                    value: v.key,
                    label: v.label,
                    count: viewCounts[v.key],
                }))}
                isSelected={key => key === viewMode}
                onToggle={setViewMode}
            />

            {assetClass === 'poster' && (presentTypes.length > 0 || someHidden) && (
                <TypeFilter present={presentTypes} {...typeChoice} />
            )}

            {assetClass === 'art' && (
                <ArtworkView
                    data={artworkData}
                    status={viewMode}
                    isLoading={artworkLoading && !artworkLoaded}
                    onRefresh={refreshArtwork}
                    onPick={(item, types) => setArtworkPicker({ item, types })}
                />
            )}

            {assetClass === 'poster' && viewMode === 'review' && (
                <MatchReviewList
                    rows={reviewRows}
                    mode="review"
                    someHidden={someHidden}
                    onRefresh={refresh}
                    onPick={setPickerItem}
                />
            )}
            {assetClass === 'poster' && viewMode === 'locked' && (
                <MatchReviewList
                    rows={lockedRows}
                    mode="locked"
                    someHidden={someHidden}
                    onRefresh={refresh}
                />
            )}
            {assetClass === 'poster' && viewMode === 'ignored' && (
                <MatchReviewList
                    rows={ignoredRows}
                    mode="ignored"
                    someHidden={someHidden}
                    onRefresh={refresh}
                />
            )}
            {assetClass === 'poster' &&
                viewMode === 'unmatched' &&
                (restHidden ? (
                    <p className="text-sm text-fg-muted">
                        Nothing to list in the types shown. Switch another one on above.
                    </p>
                ) : !hasData ? (
                    <p className="text-sm text-fg-muted">
                        {detailsError
                            ? 'Could not load the unmatched list. Try again shortly.'
                            : renamerrRunning
                              ? 'Poster Renamerr is running; reload this page when it finishes.'
                              : lastMatch
                                ? `Poster Renamerr last ran ${formatTimeAgo(lastMatch, new Date())} and found no media to check.`
                                : runStatesError
                                  ? 'No match data to show, and Poster Renamerr’s run status could not be loaded.'
                                  : 'No match data yet. This page shows Poster Renamerr’s last match: run Poster Renamerr to match your assets.'}
                    </p>
                ) : (
                    <>
                        {lastMatch && (
                            <p
                                className="mb-3 text-sm text-fg-muted"
                                title={formatDateTime(lastMatch)}
                            >
                                Based on Poster Renamerr&rsquo;s last match,{' '}
                                {formatTimeAgo(lastMatch, new Date())}.
                            </p>
                        )}
                        <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
                            {summaryTypes.map(({ key, label, icon, filter: filterFor }) => {
                                const typeData = summary[key] || {};
                                const isActive = typeFilter === filterFor;
                                return (
                                    <button
                                        key={key}
                                        type="button"
                                        aria-pressed={isActive}
                                        onClick={() =>
                                            setPosterTypeFilter(isActive ? 'all' : filterFor)
                                        }
                                        title={
                                            isActive
                                                ? 'Filtering the list by this — click to clear'
                                                : `Filter the list to ${label.toLowerCase()}`
                                        }
                                        className={`text-left p-4 rounded-lg border transition-colors ${
                                            isActive
                                                ? 'bg-surface border-primary ring-1 ring-primary/40'
                                                : 'bg-surface border-border hover:border-primary/50'
                                        }`}
                                    >
                                        <p className="text-sm text-fg-muted flex items-center gap-1.5">
                                            <span className="text-base leading-none">{icon}</span>
                                            {label}
                                        </p>
                                        <p className="text-2xl font-bold text-warning">
                                            {typeData.unmatched || 0}
                                        </p>
                                        <Coverage row={typeData} />
                                    </button>
                                );
                            })}
                        </div>

                        <UnmatchedList
                            items={items}
                            someHidden={someHidden}
                            onRefresh={refresh}
                            onPick={setPickerItem}
                            typeKey={typeFilter}
                            onTypeChange={setPosterTypeFilter}
                        />
                    </>
                ))}

            {pickerItem && (
                <PosterPickerModal
                    item={pickerItem}
                    onClose={() => setPickerItem(null)}
                    onApplied={refresh}
                />
            )}

            {artworkPicker && (
                <ArtworkPickerModal
                    item={artworkPicker.item}
                    imageTypes={artworkPicker.types}
                    onClose={() => setArtworkPicker(null)}
                    onApplied={refreshArtwork}
                />
            )}
        </div>
    );
};

export default UnmatchedAssetsPage;
