import { useState } from 'react';
import { useApiMutation } from '../../hooks/useApiData.js';
import { useToast } from '../../contexts/ToastContext.jsx';
import { postersAPI } from '../../utils/api/posters.js';
import { Modal } from '../../components/modals/Modal';
import { Button } from '../../components/ui/index.js';

const INPUT_CLS =
    'w-full p-2 bg-input border border-border rounded-md text-fg text-sm focus:border-primary focus:outline-none';
const SELECT_CLS =
    'w-full h-11 px-2 bg-input border border-border rounded-md text-fg text-sm cursor-pointer';

export const DeletePosterModal = ({ poster, onClose, onDeleted }) => {
    const { execute: deletePoster, isLoading: isDeleting } = useApiMutation(
        id => postersAPI.deletePoster(id),
        { successMessage: 'Poster deleted' }
    );
    if (!poster) return null;
    const handleDelete = async () => {
        if (!(await deletePoster(poster.id))) return;
        onClose();
        onDeleted();
    };
    return (
        <Modal isOpen onClose={onClose} size="small">
            <Modal.Header>Delete Poster</Modal.Header>
            <Modal.Body>
                <p className="text-fg-muted">
                    Are you sure you want to delete the poster for{' '}
                    <span className="font-semibold text-fg">{poster.title}</span>? This action
                    cannot be undone.
                </p>
            </Modal.Body>
            <Modal.Footer align="right">
                <Button variant="ghost" onClick={onClose}>
                    Cancel
                </Button>
                <Button variant="danger" icon="delete" onClick={handleDelete} disabled={isDeleting}>
                    {isDeleting ? 'Deleting...' : 'Delete'}
                </Button>
            </Modal.Footer>
        </Modal>
    );
};

export const DirectoryAnalysisModal = ({ analysis, onClose }) => {
    if (!analysis) return null;
    return (
        <Modal isOpen onClose={onClose} size="small">
            <Modal.Header>Directory Analysis</Modal.Header>
            <Modal.Body>
                <div className="space-y-3">
                    <div className="flex items-center justify-between p-3 rounded-lg bg-surface-alt">
                        <span className="text-fg-muted">Files Found</span>
                        <span className="font-semibold text-fg">{analysis.fileCount}</span>
                    </div>
                    <div className="flex items-center justify-between p-3 rounded-lg bg-surface-alt">
                        <span className="text-fg-muted">Total Size</span>
                        <span className="font-semibold text-fg">{analysis.totalMB} MB</span>
                    </div>
                </div>
            </Modal.Body>
            <Modal.Footer align="right">
                <Button variant="ghost" onClick={onClose}>
                    Close
                </Button>
            </Modal.Footer>
        </Modal>
    );
};

export const CreateCollectionModal = ({ isOpen, onClose, onCreated }) => {
    const [name, setName] = useState('');
    const reset = () => {
        onClose();
        setName('');
    };
    const { execute: createCollection, isLoading: isCreating } = useApiMutation(
        newName => postersAPI.createCollection({ name: newName }),
        {
            successMessage: 'Collection created',
            onSuccess: () => {
                reset();
                onCreated();
            },
        }
    );
    return (
        <Modal isOpen={isOpen} onClose={reset} size="small">
            <Modal.Header>Create Poster Collection</Modal.Header>
            <Modal.Body>
                <label className="block text-sm text-fg-muted mb-1">Collection Name</label>
                <input
                    type="text"
                    value={name}
                    onChange={e => setName(e.target.value)}
                    placeholder="My Collection"
                    className={INPUT_CLS}
                />
            </Modal.Body>
            <Modal.Footer align="right">
                <Button variant="ghost" onClick={onClose}>
                    Cancel
                </Button>
                <Button
                    variant="primary"
                    icon="add"
                    onClick={() => createCollection(name.trim())}
                    disabled={isCreating || !name.trim()}
                >
                    {isCreating ? 'Creating...' : 'Create'}
                </Button>
            </Modal.Footer>
        </Modal>
    );
};

const ORIGINAL = { size: '', format: '', quality: '85' };

/** The download request's options; quality only counts when the image is re-encoded. */
const downloadRequest = ({ size, format, quality }, filename) => ({
    ...(size && { size: Number(size) }),
    ...(format && { format }),
    ...(quality && (format || size) && { quality: Number(quality) }),
    ...(filename && { filename }),
});

export const DownloadPosterModal = ({ poster, onClose }) => {
    const toast = useToast();
    const [opts, setOpts] = useState(ORIGINAL);
    if (!poster) return null;
    const setOpt = key => e => setOpts(prev => ({ ...prev, [key]: e.target.value }));
    const handleDownload = async () => {
        try {
            await postersAPI.downloadPoster(poster.id, downloadRequest(opts, poster.title));
            toast.success('Download started');
            onClose();
        } catch {
            toast.error('Download failed');
        }
    };
    return (
        <Modal
            isOpen
            onClose={() => {
                onClose();
                setOpts(ORIGINAL);
            }}
            size="small"
        >
            <Modal.Header>Download Poster</Modal.Header>
            <Modal.Body>
                <p className="text-sm text-fg-muted mb-3">
                    {poster.title || 'Poster'} — configure download options
                </p>
                <div className="space-y-3">
                    <div>
                        <label className="block text-xs text-fg-muted mb-1">
                            Size (width in px, blank for original)
                        </label>
                        <input
                            type="number"
                            value={opts.size}
                            onChange={setOpt('size')}
                            placeholder="e.g. 500"
                            className={INPUT_CLS}
                        />
                    </div>
                    <div>
                        <label className="block text-xs text-fg-muted mb-1">Format</label>
                        <select
                            value={opts.format}
                            onChange={setOpt('format')}
                            className={SELECT_CLS}
                        >
                            <option value="">Original</option>
                            <option value="webp">WebP</option>
                            <option value="jpg">JPEG</option>
                            <option value="png">PNG</option>
                        </select>
                    </div>
                    <div>
                        <label className="block text-xs text-fg-muted mb-1">Quality (1-100)</label>
                        <input
                            type="number"
                            min="1"
                            max="100"
                            value={opts.quality}
                            onChange={setOpt('quality')}
                            className={INPUT_CLS}
                        />
                    </div>
                </div>
            </Modal.Body>
            <Modal.Footer align="right">
                <Button variant="ghost" onClick={onClose}>
                    Cancel
                </Button>
                <Button variant="primary" icon="download" onClick={handleDownload}>
                    Download
                </Button>
            </Modal.Footer>
        </Modal>
    );
};

const COLLECTION_NOTES = {
    loading: 'Loading the collections...',
    failed: 'The current collections could not be loaded.',
    ready: 'There is no collection yet. Create one first, under Collections on this page.',
};

export const AddToCollectionModal = ({
    poster,
    collections,
    collectionsState,
    onClose,
    onAdded,
}) => {
    const toast = useToast();
    const [collectionId, setCollectionId] = useState('');
    if (!poster) return null;
    const reset = () => {
        onClose();
        setCollectionId('');
    };
    const handleAdd = async () => {
        try {
            await postersAPI.addToCollection(collectionId, poster.id);
            toast.success('Added to collection');
            reset();
            onAdded();
        } catch {
            toast.error('Failed to add to collection');
        }
    };
    return (
        <Modal isOpen onClose={reset} size="small">
            <Modal.Header>Add to Collection</Modal.Header>
            <Modal.Body>
                <p className="text-sm text-fg-muted mb-3">
                    Add &ldquo;{poster.title || 'poster'}&rdquo; to a collection
                </p>
                {(collectionsState === 'failed' || collections.length === 0) && (
                    <p className="text-sm text-fg mb-3">{COLLECTION_NOTES[collectionsState]}</p>
                )}
                {collections.length > 0 && (
                    <select
                        value={collectionId}
                        onChange={e => setCollectionId(e.target.value)}
                        className={SELECT_CLS}
                    >
                        <option value="">Select a collection...</option>
                        {collections.map(col => (
                            <option key={col.id} value={col.id}>
                                {col.title || col.name}
                            </option>
                        ))}
                    </select>
                )}
            </Modal.Body>
            <Modal.Footer align="right">
                <Button variant="ghost" onClick={reset}>
                    Cancel
                </Button>
                <Button
                    variant="primary"
                    icon="playlist_add"
                    disabled={!collectionId}
                    onClick={handleAdd}
                >
                    Add
                </Button>
            </Modal.Footer>
        </Modal>
    );
};
