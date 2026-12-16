import React from 'react';
import { bloatPill, stalePill, typeBadge } from './cleanarrStyles.js';

const Chevron = ({ open, visible, onClick }) => {
    if (!visible) return <span className="w-6 h-6 shrink-0 inline-block" aria-hidden="true" />;
    return (
        <button
            type="button"
            aria-label={open ? 'Collapse' : 'Expand'}
            aria-expanded={open}
            onClick={e => {
                e.stopPropagation();
                onClick();
            }}
            className={`w-6 h-6 shrink-0 inline-flex items-center justify-center rounded-md cursor-pointer border transition-colors duration-100 ${open ? 'bg-primary border-primary' : 'bg-primary/15 border-primary/40'}`}
        >
            <span
                className={`material-symbols-outlined leading-none ${open ? 'text-on-color' : 'text-primary'}`}
                style={{
                    fontSize: '16px',
                    transform: open ? 'rotate(90deg)' : 'none',
                    transition: 'transform 120ms',
                }}
            >
                chevron_right
            </span>
        </button>
    );
};

// Row helpers — selected rows get a left accent bar + faint primary
// tint. Tree depth is encoded in the baseLeftPad argument.
const rowClass = selected =>
    `cursor-pointer border-b border-border/40 border-l-[3px] transition-colors duration-100 ${selected ? 'bg-primary/15 border-l-primary' : 'border-l-transparent'}`;
const rowStyle = (selected, baseLeftPad) => ({
    paddingLeft: selected ? `${baseLeftPad - 3}px` : `${baseLeftPad}px`,
});

const BundleTreeRow = ({
    bundle,
    tree,
    selected,
    expandedShows,
    expandedSeasons,
    onToggleShow,
    onToggleSeason,
    onSelect,
    staleCount = 0,
}) => {
    const isShow = bundle.metadata_type_label === 'show';
    const showExpanded = expandedShows.has(bundle.bundle_path);
    const bloatCount = (tree?.show || [])
        .concat(
            [...(tree?.seasons.values() || [])].flatMap(s =>
                s.posters.concat([...s.episodes.values()].flatMap(e => e.thumbs))
            )
        )
        .filter(v => !v.active && (v.cls?.source || 'uploads') !== 'plex').length;

    const showSelected = selected?.kind === 'show' && selected.bundlePath === bundle.bundle_path;

    return (
        <>
            <div
                className={`flex items-center gap-2 pr-2 py-2 ${rowClass(showSelected)}`}
                style={rowStyle(showSelected, 8)}
                onClick={() => onSelect({ kind: 'show', bundlePath: bundle.bundle_path })}
            >
                <Chevron
                    open={showExpanded}
                    visible={isShow}
                    onClick={() => onToggleShow(bundle.bundle_path)}
                />
                <div className="flex-1 min-w-0">
                    <div className="flex items-center gap-2 text-sm font-medium text-fg">
                        <span className="truncate">
                            {bundle.title || '(unknown)'}
                            {bundle.year ? ` (${bundle.year})` : ''}
                        </span>
                        <span style={typeBadge}>{bundle.metadata_type_label}</span>
                    </div>
                    <div
                        className="text-fg-muted flex items-center gap-2"
                        style={{ fontSize: '11px' }}
                    >
                        <span className="truncate">
                            {bundle.library_name || ''} · {bundle.variants.length} variants
                        </span>
                        {bloatCount > 0 && <span style={bloatPill}>● {bloatCount}</span>}
                        {staleCount > 0 && (
                            <span style={stalePill} title="Stale duplicate asset">
                                ⧉ {staleCount}
                            </span>
                        )}
                    </div>
                </div>
            </div>
            {isShow && showExpanded && tree && (
                <>
                    {[...tree.seasons.values()]
                        .sort((a, b) => a.n - b.n)
                        .map(season => {
                            const seasonKey = `${bundle.bundle_path}:${season.n}`;
                            const seasonExpanded = expandedSeasons.has(seasonKey);
                            const seasonSelected =
                                selected?.kind === 'season' &&
                                selected.bundlePath === bundle.bundle_path &&
                                selected.season === season.n;
                            const seasonBloat = season.posters
                                .concat([...season.episodes.values()].flatMap(e => e.thumbs))
                                .filter(
                                    v => !v.active && (v.cls?.source || 'uploads') !== 'plex'
                                ).length;
                            return (
                                <React.Fragment key={season.n}>
                                    <div
                                        className={`touch-target flex items-center gap-2 pr-2 py-1.5 ${rowClass(seasonSelected)}`}
                                        style={rowStyle(seasonSelected, 24)}
                                        onClick={() =>
                                            onSelect({
                                                kind: 'season',
                                                bundlePath: bundle.bundle_path,
                                                season: season.n,
                                            })
                                        }
                                    >
                                        <Chevron
                                            open={seasonExpanded}
                                            visible={season.episodes.size > 0}
                                            onClick={() =>
                                                onToggleSeason(bundle.bundle_path, season.n)
                                            }
                                        />
                                        <div
                                            className="flex-1 min-w-0 text-fg"
                                            style={{ fontSize: '13px' }}
                                        >
                                            Season {season.n}
                                            <span
                                                className="text-fg-muted ml-2"
                                                style={{ fontSize: '10px' }}
                                            >
                                                {season.posters.length} poster
                                                {season.posters.length === 1 ? '' : 's'}
                                                {season.episodes.size > 0
                                                    ? ` · ${season.episodes.size} ep${
                                                          season.episodes.size === 1 ? '' : 's'
                                                      }`
                                                    : ''}
                                                {seasonBloat > 0 && (
                                                    <span className="ml-2" style={bloatPill}>
                                                        ● {seasonBloat}
                                                    </span>
                                                )}
                                            </span>
                                        </div>
                                    </div>
                                    {seasonExpanded &&
                                        [...season.episodes.values()]
                                            .sort((a, b) => a.n - b.n)
                                            .map(episode => {
                                                const epSelected =
                                                    selected?.kind === 'episode' &&
                                                    selected.bundlePath === bundle.bundle_path &&
                                                    selected.season === season.n &&
                                                    selected.episode === episode.n;
                                                const epBloat = episode.thumbs.filter(
                                                    v =>
                                                        !v.active &&
                                                        (v.cls?.source || 'uploads') !== 'plex'
                                                ).length;
                                                return (
                                                    <div
                                                        key={episode.n}
                                                        className={`touch-target flex items-center gap-2 pr-2 py-1.5 ${rowClass(epSelected)}`}
                                                        style={rowStyle(epSelected, 48)}
                                                        onClick={() =>
                                                            onSelect({
                                                                kind: 'episode',
                                                                bundlePath: bundle.bundle_path,
                                                                season: season.n,
                                                                episode: episode.n,
                                                            })
                                                        }
                                                    >
                                                        <span className="w-6 h-6 shrink-0" />
                                                        <div
                                                            className="flex-1 min-w-0 text-fg"
                                                            style={{ fontSize: '12px' }}
                                                        >
                                                            Episode {episode.n}
                                                            <span
                                                                className="text-fg-muted ml-2"
                                                                style={{ fontSize: '10px' }}
                                                            >
                                                                {episode.thumbs.length} thumb
                                                                {episode.thumbs.length === 1
                                                                    ? ''
                                                                    : 's'}
                                                                {epBloat > 0 && (
                                                                    <span
                                                                        className="ml-2"
                                                                        style={bloatPill}
                                                                    >
                                                                        ● {epBloat}
                                                                    </span>
                                                                )}
                                                            </span>
                                                        </div>
                                                    </div>
                                                );
                                            })}
                                </React.Fragment>
                            );
                        })}
                </>
            )}
        </>
    );
};

export default BundleTreeRow;
