import { useState } from 'react';
import { postersAPI } from '../../utils/api/posters.js';
import { IconButton } from '../../components/ui/index.js';
import { StyleStamp } from '../../components/ui/StyleStamp.jsx';
import { TRANSPARENCY_BG, fileName, folderName, isArtworkType, seasonTag } from './posterAsset.js';

function PosterThumbnail({ src, alt, imageType }) {
    const [errored, setErrored] = useState(false);
    if (errored) {
        return (
            <div className="w-full h-full flex items-center justify-center text-fg-subtle">
                <span className="material-symbols-outlined text-3xl">image</span>
            </div>
        );
    }
    // Posters fill the 2:3 frame (object-cover). Additional artwork is the
    // wrong shape for that frame, so it's letterboxed (object-contain) on a
    // transparency backdrop — the whole asset shows instead of a harsh crop.
    const artwork = isArtworkType(imageType);
    return (
        <img
            src={src}
            alt={alt}
            className={`w-full h-full ${artwork ? 'object-contain p-2' : 'object-cover'}`}
            style={artwork ? TRANSPARENCY_BG : undefined}
            loading="lazy"
            onError={() => setErrored(true)}
        />
    );
}

const thumbnailUrl = item =>
    item.id
        ? postersAPI.getThumbnailUrl(item.id, 200)
        : postersAPI.getPreviewUrl(item.folder, item.file);

const tileTitle = item => {
    const suffix = [item.year, seasonTag(item)].filter(Boolean).join(' ');
    return suffix ? `${item.title} (${suffix})` : item.title;
};

// Strip {tvdb-...}, {tmdb-...}, {imdb-...} ID braces from the caption — the full
// filename remains in the title tooltip for users who need it.
const stripIds = name =>
    name
        .replace(/\s*\{[^}]*\}\s*/g, ' ')
        .replace(/\s{2,}/g, ' ')
        .trim();

// pointer-events must track opacity: a hidden bar still takes taps meant for the poster.
// gap-2 separates the 44px coarse hit boxes; max-w + wrap stop the bar clipping on dense grids.
const ACTION_BAR_CLS =
    'absolute top-1.5 right-1.5 z-10 flex flex-wrap justify-end items-center gap-2 max-w-[calc(100%-12px)] rounded-lg bg-black/55 backdrop-blur-sm p-0.5 opacity-0 pointer-events-none group-hover:opacity-100 group-hover:pointer-events-auto pointer-coarse:opacity-100 pointer-coarse:pointer-events-auto transition-fast';

const TileActions = ({ onAddToCollection, onDownload, onDelete }) => (
    <div className={ACTION_BAR_CLS}>
        <IconButton
            icon="playlist_add"
            aria-label="Add to collection"
            title="Add this poster to an existing or new collection"
            variant="ghost"
            size="small"
            onClick={onAddToCollection}
        />
        <IconButton
            icon="download"
            aria-label="Download poster"
            title="Download the poster image"
            variant="ghost"
            size="small"
            onClick={onDownload}
        />
        <IconButton
            icon="delete"
            aria-label="Delete poster"
            title="Delete this poster file from the server"
            variant="ghost"
            size="small"
            onClick={onDelete}
        />
    </div>
);

const TileCaption = ({ item, title }) => {
    const file = fileName(item);
    const folder = folderName(item);
    return (
        <div className="p-1.5 flex flex-col gap-1 flex-1" title={file || title}>
            {file && (
                <p
                    className="text-fg-muted font-mono"
                    style={{
                        fontSize: '10px',
                        lineHeight: '1.35',
                        wordBreak: 'break-word',
                        overflowWrap: 'anywhere',
                        textAlign: 'left',
                        margin: 0,
                    }}
                >
                    {stripIds(file) || file}
                </p>
            )}
            {folder && (
                <p
                    className="text-fg-subtle text-center truncate mt-auto pt-1"
                    style={{ fontSize: '9px' }}
                >
                    {folder}
                </p>
            )}
        </div>
    );
};

/** One poster in the Assets grid. */
export const AssetTile = ({ item, onEnlarge, onAddToCollection, onDownload, onDelete }) => {
    const title = tileTitle(item);
    return (
        <div className="relative rounded-lg bg-surface border border-border overflow-hidden group flex flex-col">
            {(item.folder || item.file) && (
                <button
                    type="button"
                    onClick={() => onEnlarge(item)}
                    className="bg-surface-alt overflow-hidden block w-full p-0 border-0 cursor-zoom-in"
                    aria-label={`Enlarge ${title}`}
                >
                    {/* Ratio on a plain div: WebKit does not apply aspect-ratio to form controls. */}
                    <div className="w-full" style={{ aspectRatio: '2 / 3' }}>
                        <PosterThumbnail
                            src={thumbnailUrl(item)}
                            alt={title}
                            imageType={item.image_type}
                        />
                    </div>
                </button>
            )}
            {item.style && (
                <StyleStamp
                    style={item.style}
                    className="absolute top-1.5 left-1.5 z-10 text-micro pointer-events-none"
                />
            )}
            <TileActions
                onAddToCollection={() => onAddToCollection(item)}
                onDownload={() => onDownload(item)}
                onDelete={() => onDelete(item)}
            />
            <TileCaption item={item} title={title} />
        </div>
    );
};
