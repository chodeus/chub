import { postersAPI } from '../../utils/api/posters.js';

// A Plex-owned file in use keeps the Plex frame but is badged active.
const TILE_FRAMES = {
    plex: { border: 'border-border-strong', title: 'Plex default — read-only, cannot be deleted' },
    active: { border: 'border-success ring-2 ring-success/40', title: 'Active poster in Plex' },
    bloat: { border: 'border-error/85', title: 'Unused (bloat) — candidate for cleanup' },
};
const BADGE_COLOURS = { active: 'text-success', plex: 'text-fg-subtle', bloat: 'text-error' };

const SelectBox = ({ selected, onToggle }) => (
    <button
        type="button"
        aria-label={selected ? 'Deselect variant' : 'Select variant'}
        onClick={e => {
            e.stopPropagation();
            onToggle();
        }}
        className={`absolute top-1.5 left-1.5 flex items-center justify-center w-[18px] h-[18px] rounded-[4px] border transition-colors ${
            selected ? 'bg-primary border-primary' : 'border-fg-subtle'
        }`}
        style={{ background: selected ? undefined : 'rgba(12,8,32,0.55)' }}
    >
        {selected && (
            <span className="material-symbols-outlined text-on-color text-[13px] leading-none">
                check
            </span>
        )}
    </button>
);

const VariantTile = ({ variant, selected, onToggleSelect, onPreview }) => {
    const source = variant.cls?.source || variant.source || 'uploads';
    const isPlex = source === 'plex';
    const isActive = !!variant.active;
    const deletable = !isActive && !isPlex;
    const frame = TILE_FRAMES[isPlex ? 'plex' : isActive ? 'active' : 'bloat'];
    const badge = isActive ? 'active' : isPlex ? 'plex' : 'bloat';
    const tileStyle = {
        // Poster aspect: art, banners and episode thumbs letterbox via object-contain, never crop.
        aspectRatio: '2 / 3',
        // content-box: the 3px border wraps the 2:3 area; border-box would letterbox a poster by 1-3px.
        boxSizing: 'content-box',
    };
    const imgStyle = {
        filter: isPlex ? 'grayscale(30%)' : 'none',
        opacity: deletable ? 0.75 : 1,
        // display:block prevents the default inline-img baseline gap under
        // the image.
        display: 'block',
    };
    return (
        <div
            className={`relative rounded-md overflow-hidden bg-surface cursor-pointer border-[3px] ${frame.border}`}
            style={tileStyle}
            onClick={() => onPreview(variant)}
            title={frame.title}
        >
            <img
                src={postersAPI.getPlexVariantUrl(variant.path)}
                alt={variant.filename}
                loading="lazy"
                className="w-full h-full object-contain"
                style={imgStyle}
                onError={e => {
                    e.target.style.display = 'none';
                }}
            />
            {deletable && (
                <SelectBox selected={selected} onToggle={() => onToggleSelect(variant)} />
            )}
            <span
                className={`absolute bottom-0 left-0 right-0 px-1.5 py-1 font-mono text-micro font-semibold tracking-[0.3px] ${BADGE_COLOURS[badge]}`}
                style={{
                    background: 'linear-gradient(to top, rgba(12,8,32,0.85), transparent)',
                }}
            >
                {badge}
            </span>
        </div>
    );
};

export default VariantTile;
