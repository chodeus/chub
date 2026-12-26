import { useState } from 'react';
import { Modal } from '../ui';
import { Button } from '../ui/button/Button';
import { useToast } from '../../contexts/ToastContext';
import { instancesAPI } from '../../utils/api/instances';
import { humanize } from '../../utils/tools';

/** Asks before it deletes an instance; onDeleted runs once it is gone. */
export const InstanceDeleteModal = ({ serviceType, name, url, onClose, onDeleted }) => {
    const toast = useToast();
    const [isDeleting, setIsDeleting] = useState(false);

    const handleConfirmDelete = async () => {
        setIsDeleting(true);

        try {
            const res = await instancesAPI.deleteInstance(name, serviceType);

            if (res?.data?.cache_cleared === false) toast.warning(res.message);
            else toast.success(`Instance deleted successfully: ${name}`);
            onDeleted();
        } catch (error) {
            setIsDeleting(false);
            console.error('Instance delete error:', error);
            toast.error(error.message || 'Failed to delete instance');
        }
    };

    return (
        <Modal isOpen closable={!isDeleting} onClose={onClose} size="small">
            <Modal.Header>Confirm Delete</Modal.Header>
            <Modal.Body>
                <div className="flex flex-col gap-4">
                    <p className="text-base">Are you sure you want to delete this instance?</p>
                    <div className="p-4 bg-surface-alt rounded-lg border border-border">
                        <div className="flex flex-col gap-2 text-sm">
                            <div>
                                <span className="text-fg-muted">Service:</span>{' '}
                                <span className="font-medium">{humanize(serviceType)}</span>
                            </div>
                            <div>
                                <span className="text-fg-muted">Instance:</span>{' '}
                                <span className="font-medium">{name}</span>
                            </div>
                            <div>
                                <span className="text-fg-muted">URL:</span>{' '}
                                <span className="font-medium">{url}</span>
                            </div>
                        </div>
                    </div>
                    <p className="text-sm">
                        CHUB also removes the library it read from this instance, with your locked
                        matches and ignored items, unless another instance has the same name.
                    </p>
                    <p className="text-sm text-warning">⚠️ This action cannot be undone.</p>
                </div>
            </Modal.Body>
            <Modal.Footer>
                <Button variant="secondary" onClick={onClose} disabled={isDeleting}>
                    Cancel
                </Button>
                <Button variant="danger" onClick={handleConfirmDelete} disabled={isDeleting}>
                    {isDeleting ? 'Deleting...' : 'Delete Instance'}
                </Button>
            </Modal.Footer>
        </Modal>
    );
};
