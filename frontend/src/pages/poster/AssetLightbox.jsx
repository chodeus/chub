import { postersAPI } from '../../utils/api/posters.js';
import { Modal } from '../../components/modals/Modal';
import { Button } from '../../components/ui/index.js';
import { TRANSPARENCY_BG, fileName, folderName, isArtworkType, seasonTag } from './posterAsset.js';

// The original file when its place is known: the thumbnail endpoint refuses a width over 500.
const fullImageUrl = item =>
    item.folder && item.file
        ? postersAPI.getPreviewUrl(item.folder, item.file)
        : postersAPI.getThumbnailUrl(item.id, 500);

export const AssetLightbox = ({ item, onClose, onDownload }) => {
    if (!item) return null;
    const season = seasonTag(item);
    const heading = [item.title, item.year && `(${item.year})`, season && `— ${season}`]
        .filter(Boolean)
        .join(' ');
    return (
        <Modal isOpen onClose={onClose} size="large">
            <Modal.Header>
                <span
                    className="block text-base font-semibold text-fg break-words pr-2"
                    title={heading}
                >
                    {heading}
                </span>
            </Modal.Header>
            <Modal.Body>
                <div className="flex flex-col gap-3">
                    <div className="flex items-center justify-center bg-surface-alt rounded-lg p-2">
                        <img
                            src={fullImageUrl(item)}
                            alt={item.title}
                            className="w-auto object-contain"
                            style={{
                                maxHeight: '70vh',
                                ...(isArtworkType(item.image_type) ? TRANSPARENCY_BG : {}),
                            }}
                        />
                    </div>
                    <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
                        {item.style && (
                            <>
                                <dt className="text-fg-muted">Style</dt>
                                <dd className="text-fg font-medium">{item.style}</dd>
                            </>
                        )}
                        {item.folder && (
                            <>
                                <dt className="text-fg-muted">Folder</dt>
                                <dd className="text-fg break-all">{folderName(item)}</dd>
                            </>
                        )}
                        {item.file && (
                            <>
                                <dt className="text-fg-muted">File name</dt>
                                <dd className="text-fg break-all font-mono text-xs">
                                    {fileName(item)}
                                </dd>
                            </>
                        )}
                    </dl>
                </div>
            </Modal.Body>
            <Modal.Footer align="right">
                <Button variant="ghost" onClick={onClose}>
                    Close
                </Button>
                <Button variant="primary" icon="download" onClick={() => onDownload(item)}>
                    Download
                </Button>
            </Modal.Footer>
        </Modal>
    );
};
