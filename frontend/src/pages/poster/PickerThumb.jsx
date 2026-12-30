import React, { useState } from 'react';

/** One selectable picture in the poster picker. */
const PickerThumb = ({ src, alt, label, season, title, good, busy, square, onPick }) => {
    const [failed, setFailed] = useState(false);
    return (
        <button
            type="button"
            disabled={busy}
            onClick={onPick}
            title={title}
            className={`group relative rounded-lg overflow-hidden border text-left ${
                good ? 'border-success/60' : 'border-border'
            } hover:border-primary disabled:opacity-50`}
        >
            <div
                className="bg-input flex items-center justify-center"
                style={{ aspectRatio: square ? '1 / 1' : '2 / 3' }}
            >
                {failed ? (
                    <span className="material-symbols-outlined text-fg-subtle text-3xl">
                        broken_image
                    </span>
                ) : (
                    <img
                        src={src}
                        alt={alt}
                        loading="lazy"
                        referrerPolicy="no-referrer"
                        className="object-cover w-full h-full"
                        onError={() => setFailed(true)}
                    />
                )}
            </div>
            <div className="px-2 py-1">
                <p className="text-xs text-fg-muted truncate">{label}</p>
                {season != null && <p className="text-micro text-fg-subtle">Season {season}</p>}
            </div>
            <span className="pointer-events-none absolute inset-0 flex items-center justify-center bg-primary opacity-0 group-hover:opacity-100 transition-opacity">
                <span className="material-symbols-outlined text-on-color">check</span>
            </span>
        </button>
    );
};

export default PickerThumb;
