import { useMemo } from 'react';
import BundleTreeRow from './BundleTreeRow.jsx';

/** The left pane: type tabs, title search and the bundle tree. */
const BundleTreePane = ({
    bundles,
    bundleTrees,
    staleByBundle,
    isMobile,
    tab,
    setTab,
    search,
    setSearch,
    selected,
    expandedShows,
    expandedSeasons,
    toggleShow,
    toggleSeason,
    selectNode,
}) => {
    const filteredBundles = useMemo(() => {
        return bundles.filter(b => {
            if (tab !== 'all' && b.metadata_type_label !== tab) return false;
            if (search && !(b.title || '').toLowerCase().includes(search.toLowerCase()))
                return false;
            return true;
        });
    }, [bundles, tab, search]);

    return (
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
                <span className="material-symbols-outlined text-[16px] text-fg-subtle">search</span>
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
                    <div className="text-center text-fg-subtle text-sm p-4">No matches</div>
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
                            staleCount={staleByBundle.get(bundle.bundle_path) || 0}
                        />
                    ))
                )}
            </div>
        </div>
    );
};

export default BundleTreePane;
