import { Modal } from '../../components/modals/Modal';
import { Button } from '../../components/ui/index.js';
import { MODE_META } from './CleanarrModeBar.jsx';

export const SetActiveConfirm = ({ confirmSetActive, setConfirmSetActive, handleSetActive }) => (
    <Modal isOpen={!!confirmSetActive} onClose={() => setConfirmSetActive(null)}>
        <Modal.Header>Make active in Plex?</Modal.Header>
        <Modal.Body>
            <p className="text-sm">
                This will set the selected variant as the active poster for{' '}
                <strong>{confirmSetActive?.bundle?.title || 'this item'}</strong> in Plex. The
                currently-active variant becomes bloat.
            </p>
        </Modal.Body>
        <Modal.Footer align="right">
            <Button variant="secondary" onClick={() => setConfirmSetActive(null)}>
                Cancel
            </Button>
            <Button variant="primary" onClick={handleSetActive}>
                Make active
            </Button>
        </Modal.Footer>
    </Modal>
);

export const RunConfirm = ({
    confirmRemove,
    setConfirmRemove,
    mode,
    executeCleanup,
    cleanBloat,
    cleanStale,
    cleanOrphan,
    cleanOverlaysOnly,
    selectedPaths,
}) => {
    const overlaysNote = cleanOverlaysOnly ? ' (Kometa overlays only)' : '';
    const picked = selectedPaths.size;
    const removeTargets = [
        cleanBloat &&
            (picked > 0
                ? `${picked} selected variant${picked === 1 ? '' : 's'}${overlaysNote}`
                : `every bloat variant across your entire library${overlaysNote}`),
        cleanStale && 'every stale duplicate whose current copy is on disk',
        cleanOrphan && 'every orphaned asset',
    ].filter(Boolean);
    return (
        <Modal isOpen={confirmRemove} onClose={() => setConfirmRemove(false)}>
            <Modal.Header>
                {mode === 'clear' ? 'Clear the restore directory?' : 'Permanently delete?'}
            </Modal.Header>
            <Modal.Body>
                {mode === 'clear' ? (
                    <p className="text-sm">
                        This will permanently delete{' '}
                        <strong>every file in the Restore directory</strong>. These were moved there
                        by previous &apos;Move&apos; runs and can currently still be restored;
                        clearing makes them unrecoverable.
                    </p>
                ) : (
                    <div className="text-sm space-y-2">
                        <p>This will permanently delete, from disk:</p>
                        <ul className="list-disc pl-5">
                            {removeTargets.map(target => (
                                <li key={target} className="font-semibold">
                                    {target}
                                </li>
                            ))}
                        </ul>
                        <p>
                            This cannot be undone. Consider running <em>Move</em> instead if
                            you&apos;d like to keep a copy.
                        </p>
                    </div>
                )}
            </Modal.Body>
            <Modal.Footer align="right">
                <Button variant="secondary" onClick={() => setConfirmRemove(false)}>
                    Cancel
                </Button>
                <Button
                    variant="danger"
                    onClick={() => {
                        setConfirmRemove(false);
                        executeCleanup();
                    }}
                >
                    {MODE_META[mode]?.action || 'Confirm'}
                </Button>
            </Modal.Footer>
        </Modal>
    );
};

export const BulkDeleteConfirm = ({
    confirmBulkDelete,
    setConfirmBulkDelete,
    selectedPaths,
    deleteSelected,
}) => (
    <Modal isOpen={confirmBulkDelete} onClose={() => setConfirmBulkDelete(false)}>
        <Modal.Header>
            Delete {selectedPaths.size} selected variant
            {selectedPaths.size === 1 ? '' : 's'}?
        </Modal.Header>
        <Modal.Body>
            <p className="text-sm">
                Each variant is deleted from disk immediately. This cannot be undone — use{' '}
                <em>Move</em> mode instead if you want a restore path.
            </p>
        </Modal.Body>
        <Modal.Footer align="right">
            <Button variant="secondary" onClick={() => setConfirmBulkDelete(false)}>
                Cancel
            </Button>
            <Button
                variant="danger"
                onClick={() => {
                    setConfirmBulkDelete(false);
                    deleteSelected();
                }}
            >
                Delete {selectedPaths.size}
            </Button>
        </Modal.Footer>
    </Modal>
);

export const OrphanDeleteConfirm = ({
    confirmOrphanDelete,
    setConfirmOrphanDelete,
    deleteAllOrphans,
    deleteOrphan,
}) => (
    <Modal isOpen={!!confirmOrphanDelete} onClose={() => setConfirmOrphanDelete(null)}>
        <Modal.Header>
            {confirmOrphanDelete?.all
                ? 'Delete every orphaned asset?'
                : 'Delete this orphaned asset?'}
        </Modal.Header>
        <Modal.Body>
            <p className="text-sm">
                {confirmOrphanDelete?.all ? (
                    <>
                        Runs the orphan cleanup now. Every Kometa asset is checked against your
                        library again, and the ones that still have no match are deleted from disk.
                        This cannot be undone.
                    </>
                ) : (
                    <>
                        <span className="font-mono break-all">{confirmOrphanDelete?.path}</span> is
                        deleted from disk. This cannot be undone.
                    </>
                )}
            </p>
        </Modal.Body>
        <Modal.Footer align="right">
            <Button variant="secondary" onClick={() => setConfirmOrphanDelete(null)}>
                Cancel
            </Button>
            <Button
                variant="danger"
                onClick={() => {
                    const target = confirmOrphanDelete;
                    setConfirmOrphanDelete(null);
                    if (target?.all) deleteAllOrphans();
                    else if (target?.path) deleteOrphan(target.path);
                }}
            >
                Delete
            </Button>
        </Modal.Footer>
    </Modal>
);

export const MakeActiveConfirm = ({
    confirmMakeActive,
    setConfirmMakeActive,
    detail,
    makeActiveAndDeleteRest,
}) => (
    <Modal isOpen={!!confirmMakeActive} onClose={() => setConfirmMakeActive(null)}>
        <Modal.Header>Promote variant and delete rest?</Modal.Header>
        <Modal.Body>
            <p className="text-sm">
                The ticked variant becomes the active poster in Plex for{' '}
                <strong>{detail?.breadcrumb?.[detail.breadcrumb.length - 1]?.label}</strong>, then
                every other non-Plex variant in this view is deleted from disk. Plex defaults are
                left alone. This cannot be undone.
            </p>
        </Modal.Body>
        <Modal.Footer align="right">
            <Button variant="secondary" onClick={() => setConfirmMakeActive(null)}>
                Cancel
            </Button>
            <Button variant="primary" onClick={makeActiveAndDeleteRest}>
                Make active &amp; delete rest
            </Button>
        </Modal.Footer>
    </Modal>
);
