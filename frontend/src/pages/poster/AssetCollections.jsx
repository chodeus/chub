import { useState } from 'react';
import { useConfirm } from '../../contexts/ConfirmContext.jsx';
import { useToast } from '../../contexts/ToastContext.jsx';
import { postersAPI } from '../../utils/api/posters.js';
import { Button, IconButton } from '../../components/ui/index.js';

const CollectionPosters = ({ collection, onChanged }) => {
    const toast = useToast();
    const remove = async poster => {
        try {
            await postersAPI.removeFromCollection(collection.id, poster.id);
            toast.success('Removed from collection');
            onChanged();
        } catch {
            toast.error('Failed to remove from collection');
        }
    };
    if (!Array.isArray(collection.posters) || collection.posters.length === 0) return null;
    return (
        <div className="ml-6 mt-1 space-y-1">
            {collection.posters.map(poster => (
                <div
                    key={poster.id}
                    className="flex items-center justify-between p-2 rounded bg-surface-alt text-sm"
                >
                    <span className="text-fg truncate">
                        {poster.title || poster.file || `#${poster.id}`}
                    </span>
                    <IconButton
                        icon="remove_circle_outline"
                        aria-label="Remove from collection"
                        title="Remove this poster from the collection (poster stays in your library)"
                        variant="ghost"
                        onClick={() => remove(poster)}
                    />
                </div>
            ))}
        </div>
    );
};

// Toggle and delete are SIBLINGS: IconButton renders a button, so nesting it
// would be invalid markup.
const CollectionHeader = ({ collection, open, onToggle, onDelete }) => (
    <div className="p-3 rounded-lg bg-surface border border-border flex items-center justify-between hover:bg-surface-alt">
        <button
            type="button"
            aria-expanded={open}
            className="flex items-center gap-2 min-w-0 flex-1 text-left bg-transparent border-0 p-0 cursor-pointer"
            onClick={onToggle}
        >
            <span className="material-symbols-outlined text-sm text-fg-muted">
                {open ? 'expand_less' : 'expand_more'}
            </span>
            <span className="font-medium text-fg truncate">
                {collection.name || collection.title}
            </span>
            {collection.poster_count != null && (
                <span className="text-xs text-fg-subtle">({collection.poster_count} posters)</span>
            )}
        </button>
        <IconButton
            icon="delete"
            aria-label="Delete collection"
            title="Delete this collection (poster files are not removed)"
            variant="ghost"
            size="small"
            onClick={onDelete}
        />
    </div>
);

/** The poster collections above the Assets grid; `state`: loading (first read), failed or ready. */
export const AssetCollections = ({ collections, state, onCreate, onChanged }) => {
    const toast = useToast();
    const confirm = useConfirm();
    const [openId, setOpenId] = useState(null);

    const remove = async collection => {
        const ok = await confirm({
            title: 'Delete collection',
            message: `Delete collection "${collection.name || collection.title}"? Poster files will not be removed.`,
            confirmLabel: 'Delete',
            variant: 'danger',
        });
        if (!ok) return;
        try {
            await postersAPI.deleteCollection(collection.id);
            toast.success('Collection deleted');
            if (openId === collection.id) setOpenId(null);
            onChanged();
        } catch {
            toast.error('Failed to delete collection');
        }
    };

    return (
        <section>
            <h2 className="font-display text-heading font-semibold text-fg mb-3 flex items-center gap-2.5">
                <span
                    className="material-symbols-outlined text-[18px] text-primary"
                    aria-hidden="true"
                >
                    collections_bookmark
                </span>
                Collections{collections.length > 0 && ` (${collections.length})`}
                {/* Off during the first read: a refresh would join it and miss the new collection */}
                <Button
                    variant="ghost"
                    icon="add"
                    onClick={onCreate}
                    disabled={state === 'loading'}
                >
                    Create
                </Button>
            </h2>
            {state === 'failed' && (
                <p className="text-sm text-fg-muted mb-2">
                    The current collections could not be loaded.
                </p>
            )}
            <div className="grid gap-2">
                {collections.map(collection => {
                    const open = openId === collection.id;
                    return (
                        <div key={collection.id}>
                            <CollectionHeader
                                collection={collection}
                                open={open}
                                onToggle={() => setOpenId(open ? null : collection.id)}
                                onDelete={() => remove(collection)}
                            />
                            {open && (
                                <CollectionPosters collection={collection} onChanged={onChanged} />
                            )}
                        </div>
                    );
                })}
            </div>
        </section>
    );
};
