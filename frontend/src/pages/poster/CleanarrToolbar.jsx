import { Link } from 'react-router';
import { PageHeader } from '../../components/ui/PageHeader';
import { formatBytes } from '../../utils/tools.js';

const CleanarrHeader = ({ hasScanned, stats, staleItems }) => (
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
);

const CleanarrNotes = ({ hasScanned, stats, transcoder, plexShown, unmatchedStale, orphans }) => {
    if (!hasScanned || !stats) return null;
    return (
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
                <div>{unmatchedStale.length} stale not matched to a Plex item (see below)</div>
            )}
            {orphans.length > 0 && <div>orphaned assets: {orphans.length} (see below)</div>}
        </div>
    );
};

/** The page title with the scan's summary and legend, then the notes under it. */
const CleanarrToolbar = ({
    hasScanned,
    stats,
    staleItems,
    transcoder,
    plexShown,
    unmatchedStale,
    orphans,
}) => (
    <>
        <CleanarrHeader hasScanned={hasScanned} stats={stats} staleItems={staleItems} />
        <CleanarrNotes
            hasScanned={hasScanned}
            stats={stats}
            transcoder={transcoder}
            plexShown={plexShown}
            unmatchedStale={unmatchedStale}
            orphans={orphans}
        />
    </>
);

export default CleanarrToolbar;
