import React, { useState, useEffect } from 'react';
import { Button } from '../ui/button/Button';
import Toggle from '../ui/Toggle.jsx';
import { InstanceHealth } from './InstanceHealth';
import { PlexLibraryPicker } from './PlexLibraryPicker';
import { useLibraryDraft } from './useLibraryDraft';
import { humanize } from '../../utils/tools';
import { formatDateTime } from '../../utils/datetime';
import { formatSecondsAgo } from '../../utils/schedule';

// Service identity colour + tint for the avatar.
const SERVICE_STYLE = {
    radarr: 'text-service-radarr bg-service-radarr/14',
    sonarr: 'text-service-sonarr bg-service-sonarr/14',
    lidarr: 'text-service-lidarr bg-service-lidarr/16',
    plex: 'text-service-plex bg-service-plex/14',
};

// Render an API key masked — dots plus the last few real chars (the config GET
// redacts secrets, so this is often all dots, which is fine).
const maskKey = key => {
    if (!key || typeof key !== 'string') return '';
    const tail = key.replace(/\*/g, '').slice(-4);
    return '•'.repeat(12) + tail;
};

// Relative "X ago" for the last-tested timestamp.
const formatTimestamp = timestamp => {
    if (!timestamp) return 'Never';
    const diff = Date.now() - timestamp;
    const minutes = Math.floor(diff / 60000);
    const hours = Math.floor(minutes / 60);
    if (minutes < 1) return 'Just now';
    if (minutes < 60) return `${minutes} min${minutes > 1 ? 's' : ''} ago`;
    if (hours < 24) return `${hours} hour${hours > 1 ? 's' : ''} ago`;
    return formatDateTime(timestamp);
};

/**
 * Compact instance row — service avatar, name + type pill, URL · masked key,
 * health dot + ping, and Test / Sync / Edit / Delete / enable-toggle.
 * A chevron expands a detail panel with last-tested time, snapshot freshness,
 * and (for Plex) the per-library breakdown + libraries catalog with refresh.
 */
export const InstanceCard = ({
    instance,
    serviceType,
    connectionStatus,
    healthStatus,
    instanceStats,
    plexLibraries,
    isTesting,
    isSyncing,
    onTest,
    onSync,
    onEdit,
    onDelete,
    onToggle,
    onFetchLibraries,
    onSaveLibraries,
    isSavingLibraries,
}) => {
    const [expanded, setExpanded] = useState(false);
    const serviceStyle = SERVICE_STYLE[serviceType] || 'text-fg-subtle bg-fg-subtle/14';
    const name = humanize(instance.name);
    const initial = (instance.name || '?').charAt(0).toUpperCase();
    const enabled = instance.enabled !== false;
    const isPlex = serviceType === 'plex';
    const libraryDraft = useLibraryDraft(plexLibraries);

    // Auto-load libraries the first time a Plex card is expanded so the opt-in
    // checkboxes are populated without a manual click.
    useEffect(() => {
        if (expanded && isPlex && onFetchLibraries && plexLibraries === undefined) {
            onFetchLibraries(instance.name);
        }
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [expanded, isPlex]);

    // The backend's reason why this instance is left out of the media cache, if it is.
    const notSynced = instanceStats?.not_cached;

    const libraries = instanceStats?.libraries || {};
    const libEntries = Object.entries(libraries);
    const lastTested = connectionStatus?.timestamp
        ? formatTimestamp(connectionStatus.timestamp)
        : 'Never';
    const synced =
        instanceStats?.snapshot_age_seconds != null
            ? formatSecondsAgo(instanceStats.snapshot_age_seconds)
            : null;

    // 36px real box + touch-expand's 44px coarse hit area; the row's gap-2.5
    // covers the 4px each neighbour reaches past its own edge.
    const iconBtn =
        'touch-expand w-9 h-9 rounded-lg flex items-center justify-center text-fg-muted hover:text-fg hover:bg-row-hover transition-colors disabled:opacity-50';

    return (
        <div className="rounded-xl bg-surface border border-border hover:border-border-strong transition-colors overflow-hidden">
            <div className="flex flex-wrap items-center gap-x-4 gap-y-3 px-[18px] py-[15px]">
                <span
                    className={`shrink-0 w-11 h-11 rounded-[10px] flex items-center justify-center font-display text-base font-bold ${serviceStyle}`}
                    aria-hidden="true"
                >
                    {initial}
                </span>

                <div className="flex-1 min-w-0">
                    <div className="flex items-center gap-2 min-w-0">
                        <span className="font-display text-heading font-semibold text-fg truncate">
                            {name}
                        </span>
                    </div>
                    <div
                        className="font-mono text-meta text-fg-data mt-1 truncate"
                        title={instance.url}
                    >
                        {instance.url || '—'}
                        {instance.api && (
                            <>
                                <span className="text-fg-dim"> · </span>
                                {maskKey(instance.api)}
                            </>
                        )}
                    </div>
                </div>

                <InstanceHealth
                    isTesting={isTesting}
                    healthStatus={healthStatus}
                    connectionStatus={connectionStatus}
                    notSynced={notSynced}
                />

                <div className="flex items-center gap-2.5 shrink-0 w-full justify-end sm:w-auto">
                    <Button variant="surface" size="small" onClick={onTest} disabled={isTesting}>
                        {isTesting ? 'Testing…' : 'Test'}
                    </Button>
                    <button
                        type="button"
                        onClick={onSync}
                        disabled={isSyncing}
                        className={iconBtn}
                        aria-label="Sync instance"
                        title="Sync"
                    >
                        <span className="material-symbols-outlined text-[18px]">sync</span>
                    </button>
                    <button
                        type="button"
                        onClick={onEdit}
                        className={iconBtn}
                        aria-label="Edit instance"
                        title="Edit"
                    >
                        <span className="material-symbols-outlined text-[18px]">edit</span>
                    </button>
                    <button
                        type="button"
                        onClick={onDelete}
                        className={`${iconBtn} hover:text-error`}
                        aria-label="Delete instance"
                        title="Delete"
                    >
                        <span className="material-symbols-outlined text-[18px]">delete</span>
                    </button>
                    <button
                        type="button"
                        onClick={() => setExpanded(e => !e)}
                        className={iconBtn}
                        aria-label={expanded ? 'Hide details' : 'Show details'}
                        aria-expanded={expanded}
                        title="Details"
                    >
                        <span
                            className="material-symbols-outlined text-[18px] transition-transform"
                            style={{ transform: expanded ? 'rotate(180deg)' : 'none' }}
                        >
                            expand_more
                        </span>
                    </button>
                    {onToggle && (
                        <Toggle
                            checked={enabled}
                            onChange={v => onToggle(instance.name, v)}
                            label={`Enable ${name}`}
                            className="ml-1"
                        />
                    )}
                </div>
            </div>

            {expanded && (
                <div className="px-[18px] pb-4 pt-1 border-t border-border-light flex flex-col gap-3 text-dense">
                    <div className="flex flex-wrap gap-x-6 gap-y-1 font-mono text-meta text-fg-subtle pt-3">
                        <span>
                            <span className="text-fg-subtle">last tested</span>{' '}
                            <span className="text-fg-muted">{lastTested}</span>
                        </span>
                        {synced && (
                            <span>
                                <span className="text-fg-subtle">synced</span>{' '}
                                <span className="text-fg-muted">{synced}</span>
                            </span>
                        )}
                    </div>
                    {notSynced && <p className="text-fg-muted">{notSynced}</p>}

                    {/* Plex per-library breakdown */}
                    {isPlex && libEntries.length > 0 && (
                        <div className="font-mono text-meta text-fg-subtle flex flex-wrap gap-x-4 gap-y-1">
                            {libEntries.map(([lib, count]) => (
                                <span key={lib}>
                                    <span className="text-success">{count}</span> {lib}
                                </span>
                            ))}
                        </div>
                    )}

                    {isPlex && (
                        <PlexLibraryPicker
                            plexLibraries={plexLibraries}
                            draft={libraryDraft}
                            onFetch={onFetchLibraries && (() => onFetchLibraries(instance.name))}
                            onSave={onSaveLibraries}
                            isSaving={isSavingLibraries}
                        />
                    )}
                </div>
            )}
        </div>
    );
};

export default InstanceCard;
