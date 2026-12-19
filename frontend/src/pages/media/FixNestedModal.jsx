import React, { useEffect, useState } from 'react';
import { useApiMutation } from '../../hooks/useApiData.js';
import { useLatestRef } from '../../hooks/useLatestRef.js';
import { useToast } from '../../contexts/ToastContext.jsx';
import { nestarrAPI } from '../../utils/api/nestarr.js';
import { Modal } from '../../components/modals/Modal';
import { Button } from '../../components/ui/index.js';
import Spinner from '../../components/ui/Spinner.jsx';

const fixParams = issue => ({
    instance_type: issue.nested.instance_type,
    instance_name: issue.nested.instance,
    media_id: issue.nested.media_id,
    target_path: issue.suggested_path,
});

const RenamePreview = ({ renames, instance }) => (
    <div className="mt-3">
        <span className="text-xs text-fg-muted block mb-1">
            Pending file renames (from {instance} naming format)
        </span>
        <div className="space-y-1 max-h-40 overflow-y-auto">
            {renames.map(r => (
                <div key={r.existing_path} className="p-2 rounded bg-surface-alt text-xs font-mono">
                    <div className="text-fg-muted truncate">{r.existing_path}</div>
                    <div className="text-success truncate">→ {r.new_path}</div>
                </div>
            ))}
        </div>
    </div>
);

const MoveSummary = ({ issue, preview }) => (
    <p className="text-fg-muted">
        Move <span className="font-semibold text-fg">{preview.title || issue.nested?.title}</span>
        {preview.year ? ` (${preview.year})` : ''} out of{' '}
        <span className="font-semibold text-fg">{issue.parent?.title}</span>
        &apos;s folder?
    </p>
);

const MovePaths = ({ issue, preview }) => (
    <>
        <div className="mt-3 p-2 rounded bg-surface-alt">
            <span className="text-xs text-fg-muted block">Current path</span>
            <span className="text-sm font-mono text-fg break-all">
                {preview.current_path || issue.nested?.path}
            </span>
        </div>
        <div className="mt-2 p-2 rounded bg-surface-alt">
            <span className="text-xs text-fg-muted block">Move to</span>
            <span className="text-sm font-mono text-success break-all">
                {preview.target_path || issue.suggested_path}
            </span>
        </div>
    </>
);

const RenameNote = ({ issue, renames }) => {
    if (!renames) return null;
    if (renames.length === 0) {
        return (
            <p className="text-xs text-fg-muted mt-2">
                No file renames pending — names already match the naming format.
            </p>
        );
    }
    return <RenamePreview renames={renames} instance={issue.nested?.instance} />;
};

const MovePlan = ({ issue, preview }) => {
    const known = preview || {};
    return (
        <>
            <MoveSummary issue={issue} preview={known} />
            <MovePaths issue={issue} preview={known} />
            <RenameNote issue={issue} renames={known.rename_preview} />
        </>
    );
};

/** Preview, then move, one nested item out of its parent's folder; mount one per issue. */
export const FixNestedModal = ({ issue, onClose, onFixed }) => {
    const toast = useToast();
    const latest = useLatestRef({ toast, onClose });
    const [preview, setPreview] = useState(null);
    const [loading, setLoading] = useState(true);

    useEffect(() => {
        const request = new AbortController();
        nestarrAPI
            .preview(fixParams(issue), request.signal)
            .then(result => {
                if (request.signal.aborted) return;
                setPreview(result?.data || null);
                setLoading(false);
            })
            .catch(err => {
                if (request.signal.aborted) return;
                const reason = err?.message ? `: ${err.message}` : '';
                latest.current.toast.error(`Failed to load preview${reason}`);
                latest.current.onClose();
            });
        return () => request.abort();
    }, [issue, latest]);

    const { execute: runFix, isLoading: fixing } = useApiMutation(
        () => nestarrAPI.fix(fixParams(issue)),
        { successMessage: 'Nested media item moved successfully' }
    );

    // A failed move has shown its error toast and keeps the card; closing waits for the move.
    const handleFix = async () => {
        if (await runFix()) onFixed();
    };

    return (
        <Modal isOpen onClose={onClose} size="medium" closable={!fixing}>
            <Modal.Header>Fix Nested Media</Modal.Header>
            <Modal.Body>
                {loading ? (
                    <Spinner size="medium" text="Loading preview..." center />
                ) : preview?.already_correct ? (
                    <p className="text-fg-muted">
                        This item is already at the correct path — no action needed.
                    </p>
                ) : (
                    <MovePlan issue={issue} preview={preview} />
                )}
            </Modal.Body>
            <Modal.Footer align="right">
                <Button variant="ghost" onClick={onClose} disabled={fixing}>
                    Cancel
                </Button>
                {!loading && !preview?.already_correct && (
                    <Button
                        variant="primary"
                        icon="drive_file_move"
                        onClick={handleFix}
                        disabled={fixing}
                    >
                        {fixing ? 'Moving...' : 'Confirm Move'}
                    </Button>
                )}
            </Modal.Footer>
        </Modal>
    );
};
