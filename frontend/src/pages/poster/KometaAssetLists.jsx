import { IconButton, LoadingButton } from '../../components/ui/index.js';
import { formatBytes } from '../../utils/tools.js';
import { stalePill, typeBadge } from './cleanarrStyles.js';

export const StaleDuplicatesList = ({ items, plexShown }) => {
    if (items.length === 0) return null;
    return (
        <section className="rounded-lg border border-border bg-surface mt-4 p-4">
            <div className="flex items-center gap-2 mb-3">
                <h2 className="text-sm font-semibold text-fg">
                    {plexShown ? 'Stale duplicates without a Plex poster row' : 'Stale duplicates'}
                </h2>
                <span style={typeBadge}>{items.length}</span>
                <span className="text-fg-subtle text-xs">
                    Renamed asset folders and files
                    {plexShown ? " whose title isn't in the Plex bundle scan" : ''} — the Stale pass
                    still moves or removes each once its current copy is in place
                </span>
            </div>
            <div className="overflow-y-auto" style={{ maxHeight: '320px' }}>
                {items.map(s => (
                    <div
                        key={s.folder || s.name}
                        className="flex items-center justify-between gap-2 py-1.5 border-b border-border text-sm"
                    >
                        <span className="truncate text-fg-muted">
                            <span style={stalePill}>⧉</span> {s.name}
                            <span className="text-fg-subtle"> → {s.canonical}</span>
                        </span>
                        <span
                            className="text-fg-subtle text-xs whitespace-nowrap"
                            title="Space removing it frees"
                        >
                            {formatBytes(s.size)}
                        </span>
                    </div>
                ))}
            </div>
        </section>
    );
};

export const OrphanedAssetsList = ({ orphans, enqueuing, busy, onDelete }) => {
    if (orphans.length === 0) return null;
    return (
        <section className="rounded-lg border border-border bg-surface mt-4 p-4">
            <div className="flex flex-wrap items-center gap-2 mb-3">
                <h2 className="text-sm font-semibold text-fg">Orphaned assets</h2>
                <span style={typeBadge}>{orphans.length}</span>
                <span className="text-fg-subtle text-xs">
                    Kometa assets with no matching media in your library
                </span>
                <LoadingButton
                    className="ml-auto"
                    size="small"
                    variant="danger"
                    loading={enqueuing}
                    loadingText="Starting…"
                    disabled={busy}
                    onClick={() => onDelete({ all: true })}
                >
                    Delete all
                </LoadingButton>
            </div>
            <div className="overflow-y-auto" style={{ maxHeight: '320px' }}>
                {orphans.map(o => (
                    <div
                        key={o.path}
                        className="flex items-center gap-2 py-1.5 border-b border-border text-sm"
                    >
                        <span className="truncate text-fg-muted mr-auto">{o.path}</span>
                        <span
                            className="text-fg-subtle text-xs whitespace-nowrap"
                            title="Space deleting it frees"
                        >
                            {formatBytes(o.size)}
                        </span>
                        <IconButton
                            icon="delete"
                            size="small"
                            aria-label={`Delete ${o.path}`}
                            title="Delete this orphan"
                            disabled={busy}
                            onClick={() => onDelete({ path: o.path })}
                        />
                    </div>
                ))}
            </div>
        </section>
    );
};
