import React, { useEffect, useState } from 'react';
import { useApiMutation } from '../../hooks/useApiData.js';
import { useToast } from '../../contexts/ToastContext.jsx';
import { mediaAPI } from '../../utils/api/media.js';
import { Modal } from '../../components/modals/Modal';
import { Button } from '../../components/ui/index.js';
import Spinner from '../../components/ui/Spinner.jsx';
import { formatDate } from '../../utils/datetime.js';
import { showDeleteOutcome } from '../../utils/deleteOutcome.js';
import { dupIds } from './duplicateGroups.js';

const MemberFacts = ({ member, live }) => (
    <div className="flex items-center flex-wrap gap-2 text-xs text-fg-muted mt-1">
        <span className="px-1.5 py-0.5 rounded bg-surface-alt">
            {member.instance_name || 'unknown'}
        </span>
        <span className="capitalize">{member.asset_type}</span>
        {member.year && <span>{member.year}</span>}
        <span className="font-mono text-fg-subtle">arr_id {member.arr_id ?? '—'}</span>
        {live.size_human && <span className="font-medium text-fg">{live.size_human}</span>}
        {live.quality && (
            <span className="px-1.5 py-0.5 rounded bg-surface-alt">{live.quality}</span>
        )}
        {live.file_count != null && (
            <span>
                {live.file_count}
                {live.total_count != null && ` / ${live.total_count}`} file
                {live.file_count === 1 ? '' : 's'}
            </span>
        )}
        {live.status && <span className="capitalize">{live.status}</span>}
        {live.added && (
            <span className="text-fg-subtle" title={live.added}>
                added {formatDate(live.added)}
            </span>
        )}
    </div>
);

const MemberOption = ({ member, keep, onKeep }) => {
    const live = member.live || {};
    const path = live.path || member.folder;
    return (
        <label
            className={`flex items-start gap-3 p-3 rounded-lg border cursor-pointer transition-colors ${
                keep
                    ? 'border-primary bg-primary/5'
                    : 'border-border bg-surface hover:border-secondary'
            }`}
        >
            <input
                type="radio"
                name="keep-duplicate"
                checked={keep}
                onChange={onKeep}
                className="accent-primary mt-1"
            />
            <div className="flex-1 min-w-0">
                <div className="flex items-center flex-wrap gap-2">
                    <span className="font-medium text-fg truncate">
                        {live.title || member.title || `ID: ${member.id}`}
                    </span>
                    {live.monitored === false && (
                        <span className="text-xs px-1.5 py-0.5 rounded bg-warning/10 text-warning">
                            unmonitored
                        </span>
                    )}
                    {member.error && (
                        <span className="text-xs px-1.5 py-0.5 rounded bg-error/10 text-error">
                            {member.error}
                        </span>
                    )}
                </div>
                <MemberFacts member={member} live={live} />
                {path && (
                    <div className="text-xs font-mono text-fg-subtle mt-1 truncate" title={path}>
                        {path}
                    </div>
                )}
            </div>
            {keep && (
                <span className="text-xs px-2 py-0.5 rounded-full bg-success/10 text-success font-medium shrink-0 mt-1">
                    Keep
                </span>
            )}
        </label>
    );
};

/** Live details of each copy in ``target``: null while loading, [] when it has no ids or the request fails. */
const useGroupMembers = target => {
    const [members, setMembers] = useState(null);
    const [failed, setFailed] = useState(false);
    useEffect(() => {
        const ids = dupIds(target);
        if (ids.length === 0) return;
        let cancelled = false;
        mediaAPI
            .fetchDuplicateMembers(ids)
            .then(result => {
                if (!cancelled) setMembers(result?.data?.members || []);
            })
            .catch(() => {
                if (cancelled) return;
                setFailed(true);
                setMembers([]);
            });
        return () => {
            cancelled = true;
        };
    }, [target]);
    return dupIds(target).length ? { members, failed } : { members: [], failed: false };
};

/** Pick the copy of a duplicate group or folder collision to keep; mount one per target. */
export const ResolveDuplicatesModal = ({ target, onClose, onResolved }) => {
    const toast = useToast();
    const [keepId, setKeepId] = useState(null);
    const [deleteFiles, setDeleteFiles] = useState(false);
    const { members, failed } = useGroupMembers(target);

    const { execute: resolveGroup, isLoading: isResolving } = useApiMutation(
        () =>
            mediaAPI.resolveDuplicates(target.normalized_title || '0', {
                keepId,
                removeIds: dupIds(target).filter(id => id !== keepId),
                deleteFiles,
            }),
        {
            showSuccessToast: false,
            onSuccess: result => showDeleteOutcome(toast, result?.data, 'Duplicate group resolved'),
        }
    );

    // Closing is blocked while a resolve runs: unmounting would drop its outcome toast and the reload.
    const handleResolve = async () => {
        if (keepId && (await resolveGroup())) onResolved();
    };

    return (
        <Modal isOpen onClose={onClose} size="medium" closable={!isResolving}>
            <Modal.Header>Resolve Duplicates</Modal.Header>
            <Modal.Body>
                <p className="text-fg-muted mb-3">
                    Select which copy of{' '}
                    <span className="font-semibold text-fg">
                        {target.title || target.normalized_title}
                    </span>{' '}
                    to keep. The others will be removed.
                </p>
                {!members && <Spinner size="medium" text="Fetching live details..." center />}
                {failed && (
                    <p className="text-sm text-fg-subtle">
                        Couldn&apos;t load copy details for this group.
                    </p>
                )}
                {members && (
                    <div className="grid gap-2">
                        {members.map(m => (
                            <MemberOption
                                key={m.id}
                                member={m}
                                keep={keepId === m.id}
                                onKeep={() => setKeepId(m.id)}
                            />
                        ))}
                    </div>
                )}
                <label className="touch-expand flex items-center gap-2 mt-3 cursor-pointer">
                    <input
                        type="checkbox"
                        checked={deleteFiles}
                        onChange={e => setDeleteFiles(e.target.checked)}
                        className="rounded border-border"
                    />
                    <span className="text-sm text-fg-muted">
                        Delete files from disk for removed copies
                    </span>
                </label>
            </Modal.Body>
            <Modal.Footer align="right">
                <Button variant="ghost" onClick={onClose} disabled={isResolving}>
                    Cancel
                </Button>
                <Button
                    variant="primary"
                    icon="auto_fix_high"
                    onClick={handleResolve}
                    disabled={isResolving || !keepId}
                >
                    {isResolving ? 'Resolving...' : 'Resolve'}
                </Button>
            </Modal.Footer>
        </Modal>
    );
};
