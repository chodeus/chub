import React from 'react';
import { Button } from '../../components/ui/index.js';
import { ManageSectionHeader } from './ManageSectionHeader.jsx';
import { dupKey } from './duplicateGroups.js';

const parseList = json => {
    try {
        const list = JSON.parse(json || '[]');
        return Array.isArray(list) ? list : [];
    } catch {
        return [];
    }
};

const splitList = csv => (csv || '').split(',').map(s => s.trim());

/** A collision's copies: the backend sends ids, titles, identities and folders in one member order. */
const collisionMembers = dup => {
    const titles = parseList(dup.titles);
    const folders = parseList(dup.folders);
    const identities = splitList(dup.identities);
    return splitList(dup.ids).map((id, i) => ({
        id,
        title: titles[i] || '',
        identity: identities[i] || '',
        folder: folders[i] || '',
    }));
};

const CollisionCard = ({ dup, onResolve }) => {
    const uniqueInstances = [...new Set(splitList(dup.instances))].filter(Boolean);
    const members = collisionMembers(dup);
    const titled = members.filter(m => m.title);
    const foldered = members.filter(m => m.folder);
    return (
        <div className="p-3 rounded-lg bg-surface border border-border flex flex-col gap-2">
            <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
                <div className="flex items-center gap-2 min-w-0">
                    <span className="font-medium text-fg truncate">{dup.normalized_title}</span>
                    {dup.year && <span className="text-fg-muted flex-shrink-0">({dup.year})</span>}
                </div>
                <div className="flex items-center flex-wrap gap-2 sm:gap-3">
                    <span className="text-sm font-medium text-fg-muted">{dup.count} similar</span>
                    <div className="flex items-center flex-wrap gap-1">
                        {uniqueInstances.map(inst => (
                            <span
                                key={inst}
                                className="text-xs px-2 py-0.5 rounded-full bg-surface-alt text-fg-muted"
                            >
                                {inst}
                            </span>
                        ))}
                    </div>
                    <Button
                        variant="ghost"
                        icon="auto_fix_high"
                        disabled={!onResolve}
                        title={onResolve ? undefined : 'Wait for the cache refresh to finish'}
                        onClick={() => onResolve(dup)}
                    >
                        Resolve
                    </Button>
                </div>
            </div>
            {titled.length > 0 && (
                <div className="flex flex-col gap-0.5 text-xs text-fg-muted">
                    {titled.map(m => (
                        <span key={m.id} className="truncate">
                            {m.title}
                            {m.identity && (
                                <span className="text-fg-subtle ml-2">[{m.identity}]</span>
                            )}
                        </span>
                    ))}
                </div>
            )}
            {foldered.length > 0 && (
                <div className="flex flex-col gap-0.5 text-xs font-mono text-fg-subtle">
                    {foldered.map(m => (
                        <span key={m.id} className="truncate" title={m.folder}>
                            {m.folder}
                        </span>
                    ))}
                </div>
            )}
        </div>
    );
};

/** Rows with one normalized title whose ids can't tell them apart; null onResolve disables Resolve. */
export const FolderCollisions = ({ collisions, onResolve }) => {
    if (collisions.length === 0) return null;
    return (
        <section className="mt-9">
            <ManageSectionHeader
                icon="folder_copy"
                iconClass="text-error"
                title="Folder collisions"
                count={`${collisions.length} group${collisions.length === 1 ? '' : 's'}`}
                countClass="bg-error/15 text-error"
            />
            <p className="text-xs text-fg-subtle -mt-1.5 mb-3">
                Same normalized title with missing or ambiguous external IDs — can&apos;t be told
                apart from metadata alone. Review before resolving.
            </p>
            <div className="grid gap-2">
                {collisions.slice(0, 10).map(dup => (
                    <CollisionCard key={dupKey(dup)} dup={dup} onResolve={onResolve} />
                ))}
            </div>
        </section>
    );
};
