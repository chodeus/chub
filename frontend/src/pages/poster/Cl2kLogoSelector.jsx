import React, { useState } from 'react';

import { useToast } from '../../contexts/ToastContext.jsx';
import { Button, Toggle } from '../../components/ui/index.js';
import Spinner from '../../components/ui/Spinner.jsx';
import { thumbUrl, readFileAsDataURL } from './cl2kHelpers.js';
import { ART_SOURCES, LOGO_SOURCES, SourceSelector } from './Cl2kPanelParts.jsx';
import { BrushMask } from './Cl2kMaskEditor.jsx';
import { AspectSpacer, GDrivePicker } from './Cl2kPickers.jsx';

// A logo source picker shared by the render + uploaded-canvas flows. Pick a
// TMDB/fanart logo, or upload a custom PNG. A custom logo takes priority and
// hides the grid until removed; the chosen logo is whitened + placed on the CL2K
// guides by the backend (renderer._place_logo), so any source is CL2K-correct.
// `scale`/`onScale` (optional) expose the logo-size override: 1.0 = the strict
// CL2K guide box; raising it relaxes the height clamp so tall/boxy logos
// (sticker-style, < ~3:1 aspect) render readable instead of stamp-sized.
// `yOffset`/`onYOffset` (optional) shift the logo vertically (px from the locked
// baseline; positive = down) — the template treats the vertical as judgement,
// and hand-made posters hang oversized logos below the bottom guide.
export const LogoSelector = ({
    label = 'Logo',
    logos = [],
    loading = false,
    selected,
    onSelect,
    customLogo,
    onCustomChange,
    scale,
    onScale,
    yOffset,
    onYOffset,
    whiten, // effective CL2K-whiten state (config default until overridden)
    onWhiten,
    flat, // flat pure-white silhouette (no two-tone keylines); wins over whiten
    onFlat,
    logo3d, // 3D/extruded art: keep the lit face, drop the extrusion; wins over flat
    onLogo3d,
    invert, // invert logo: white -> transparent, black -> white (plate/sticker art)
    onInvert,
    touchUpUrl, // processed (un-flipped) logo for the B/W touch-up brush
    onFlipMask,
    flipMask = null, // strokes made so far, so a re-opened brush re-seeds its canvas
    source, // optional per-picker source ('tmdb'|'fanart'|'plex'|'upload'|'gdrive')
    onSource,
    // 'gdrive': `- logo` assets from the sync cache; picking imports bytes like an
    // upload. null = call site not wired for GDrive (also withholds the source tab).
    gdrive = null,
    emptyText = 'No logos from this source — a text wordmark is used as fallback.',
    // Pure-presentational split for the 3-column studio: 'picker' renders only the
    // source tabs + grid (left column), 'controls' renders only the colour-mode
    // tabs + sliders + touch-up (right column). Undefined = the whole card (the
    // LogoAssetPanel call site, unchanged). No handler/state logic differs by
    // variant — props still flow identically.
    variant,
}) => {
    // Read from context rather than threaded: four call sites, only this one error.
    const toast = useToast();
    const [showTouchUp, setShowTouchUp] = useState(false);
    // Presentational split: 'picker' = grid only; 'controls' = colour mode +
    // sliders + invert (no touch-up); 'touchup' = the B/W touch-up brush only;
    // undefined = the whole card (LogoAssetPanel call site, unchanged).
    const showPicker = variant !== 'controls' && variant !== 'touchup';
    const showControls = variant !== 'picker' && variant !== 'touchup';
    const showTouchUpSection = variant !== 'picker' && variant !== 'controls';
    const onFile = async e => {
        const f = e.target.files?.[0];
        e.target.value = ''; // allow re-selecting the same file
        if (!f) return;
        try {
            const url = await readFileAsDataURL(f);
            onCustomChange({ b64: url.split(',').pop(), name: f.name, url });
        } catch (err) {
            toast.error(err.message || 'Could not read that image');
        }
    };
    const tabCls = active =>
        `flex-1 text-center px-3 py-1.5 rounded-md text-xs ${
            active ? 'bg-primary text-on-color font-semibold' : 'text-fg-muted hover:text-fg'
        }`;
    const colorTabs = onWhiten && (
        <div className="flex gap-1 p-1 rounded-lg bg-surface-inset border border-border">
            <button
                type="button"
                className={tabCls(whiten && !flat && !logo3d)}
                onClick={() => {
                    onWhiten(true);
                    onFlat?.(false);
                    onLogo3d?.(false);
                }}
                title="CL2K two-tone: white fills, black keylines"
            >
                CL2K white
            </button>
            <button
                type="button"
                className={tabCls(!whiten && !flat && !logo3d)}
                onClick={() => {
                    onWhiten(false);
                    onFlat?.(false);
                    onLogo3d?.(false);
                    onInvert?.(false); // hidden outside CL2K white — don't keep sending it
                }}
                title="Keep the logo's original colors"
            >
                Original
            </button>
            {onFlat && (
                <button
                    type="button"
                    className={tabCls(flat && !logo3d)}
                    onClick={() => {
                        onFlat(true);
                        onWhiten(false);
                        onLogo3d?.(false);
                        onInvert?.(false);
                    }}
                    title="Flat pure-white silhouette (no keylines) — for outline/stylised logos"
                >
                    Flat white
                </button>
            )}
            {onLogo3d && (
                <button
                    type="button"
                    className={tabCls(logo3d)}
                    onClick={() => {
                        onLogo3d(true);
                        onFlat?.(false);
                        onWhiten(false);
                        onInvert?.(false);
                    }}
                    title="3D / extruded art: keep the lit letter faces, drop the extrusion and shadow"
                >
                    3D
                </button>
            )}
        </div>
    );
    const cardCls = variant
        ? 'flex flex-col gap-3'
        : 'bg-surface border border-border rounded-lg p-3';
    return (
        <div className={cardCls}>
            {showPicker && (
                <>
                    <div className="flex items-center justify-between mb-2">
                        {variant ? (
                            <span className="eyebrow">Logo / wordmark</span>
                        ) : (
                            <h3 className="text-sm font-medium text-fg">{label}</h3>
                        )}
                        <div className="flex items-center gap-1.5">
                            {!variant && colorTabs}
                            {onSource ? (
                                <SourceSelector
                                    value={source}
                                    onChange={onSource}
                                    // Only offer the GDrive tab where a picker
                                    // handler was actually wired — LogoAssetPanel
                                    // reuses this component without one.
                                    sources={gdrive?.onPick ? LOGO_SOURCES : ART_SOURCES}
                                />
                            ) : (
                                <label className="inline-flex items-center gap-1.5 px-2 py-1 rounded-md text-xs border border-border text-fg-muted hover:border-primary cursor-pointer">
                                    <span className="material-symbols-outlined text-sm">
                                        upload
                                    </span>
                                    Upload custom
                                    <input
                                        type="file"
                                        accept="image/*"
                                        className="hidden"
                                        onChange={onFile}
                                    />
                                </label>
                            )}
                        </div>
                    </div>
                    {/* 'Upload' source with nothing uploaded yet → a dropzone (the chosen
                file then shows in the customLogo card below). */}
                    {onSource && source === 'upload' && !customLogo ? (
                        <label className="flex flex-col items-center justify-center gap-1 rounded-md border-2 border-dashed border-border text-fg-subtle text-xs py-6 cursor-pointer hover:border-primary">
                            <span className="material-symbols-outlined">upload</span>
                            Upload a logo (PNG, transparent)
                            <input
                                type="file"
                                accept="image/*"
                                className="hidden"
                                onChange={onFile}
                            />
                        </label>
                    ) : onSource && source === 'gdrive' && gdrive && !customLogo ? (
                        <GDrivePicker kind="logo" gdrive={gdrive} />
                    ) : customLogo ? (
                        <div className="flex items-center gap-3 rounded-md border-2 border-primary bg-black p-2">
                            <img
                                src={customLogo.url}
                                alt="Custom logo"
                                className="h-14 w-auto max-w-[60%] object-contain"
                            />
                            <span className="flex-1 truncate text-xs text-fg-muted">
                                {customLogo.name}
                            </span>
                            <Button
                                onClick={() => onCustomChange(null)}
                                variant="secondary"
                                icon="close"
                                size="small"
                            >
                                Remove
                            </Button>
                        </div>
                    ) : loading ? (
                        <div className="text-xs py-4">
                            <Spinner size="small" text="Loading…" />
                        </div>
                    ) : logos.length === 0 ? (
                        <div className="text-xs text-fg-subtle py-2">{emptyText}</div>
                    ) : (
                        <div className="grid grid-cols-2 sm:grid-cols-3 gap-2 max-h-72 overflow-auto">
                            {logos.map((it, idx) => {
                                const path = it.file_path;
                                const isSel = selected === path;
                                return (
                                    <button
                                        key={`${path}-${idx}`}
                                        type="button"
                                        onClick={() => onSelect(isSel ? null : path)}
                                        aria-pressed={isSel}
                                        className={`relative rounded-md overflow-hidden border-2 bg-black transition-all ${
                                            isSel
                                                ? 'border-primary ring-2 ring-primary/40'
                                                : 'border-border hover:border-primary'
                                        }`}
                                        title={it.width ? `${it.width}×${it.height}` : path}
                                    >
                                        <AspectSpacer aspect="aspect-video" />
                                        <img
                                            src={thumbUrl(it.url || path)}
                                            alt=""
                                            loading="lazy"
                                            className="absolute inset-0 w-full h-full object-contain"
                                        />
                                        {isSel && (
                                            <span className="absolute top-1 right-1 inline-flex items-center justify-center w-5 h-5 rounded-full bg-primary text-on-color">
                                                <span className="material-symbols-outlined text-sm">
                                                    check
                                                </span>
                                            </span>
                                        )}
                                    </button>
                                );
                            })}
                        </div>
                    )}
                </>
            )}
            {showControls && variant && colorTabs}
            {onScale && showControls && (
                <label className="mt-2 flex items-center gap-2 text-xs text-fg-muted">
                    <span className="w-24">Logo size</span>
                    <input
                        type="range"
                        min="50"
                        max="250"
                        step="5"
                        value={Math.round((scale ?? 1) * 100)}
                        onChange={e => onScale(Number(e.target.value) / 100)}
                        className="flex-1"
                    />
                    <span className="w-10 text-right">{Math.round((scale ?? 1) * 100)}%</span>
                </label>
            )}
            {onYOffset && showControls && (
                <label className="mt-2 flex items-center gap-2 text-xs text-fg-muted">
                    <span className="w-24">Logo position</span>
                    <input
                        type="range"
                        min="-300"
                        max="100"
                        step="5"
                        value={yOffset ?? 0}
                        onChange={e => onYOffset(Number(e.target.value))}
                        className="flex-1"
                    />
                    <span className="w-10 text-right">
                        {(yOffset ?? 0) > 0 ? `+${yOffset}` : (yOffset ?? 0)}
                    </span>
                </label>
            )}
            {/* Invert logo: plate/sticker art (a solid light plate with dark text)
                whitens into a white box — the OPPOSITE of a clearlogo. Inverting
                makes darkness the opacity: black text -> solid white, the plate ->
                transparent. Only meaningful on the CL2K-white two-tone. */}
            {onInvert && whiten && showControls && (
                <div className="mt-2 flex items-center justify-between gap-3">
                    <div className="min-w-0">
                        <span className="text-xs text-fg-muted">Invert logo</span>
                        <span className="block text-meta text-fg-subtle">
                            white becomes transparent, black becomes white (for plate/sticker logos)
                        </span>
                    </div>
                    <Toggle checked={!!invert} onChange={onInvert} label="Invert logo" />
                </div>
            )}
            {/* B/W touch-up: a global two-tone map can't decide interior accents
                that share saturation + luma with their surroundings — brush those
                regions to flip black↔white. Drawn over the UN-flipped processed
                logo so the accumulated strokes stay valid; the live overlay and
                the render apply the flip. */}
            {onFlipMask && touchUpUrl && whiten && showTouchUpSection && (
                <div className="mt-2">
                    <button
                        type="button"
                        onClick={() => setShowTouchUp(s => !s)}
                        className="px-2.5 py-1 text-xs rounded-md border bg-surface text-fg-muted border-border hover:border-primary"
                    >
                        {showTouchUp ? 'Hide colour fix' : 'Fix a mis-coloured area (optional)'}
                    </button>
                    {showTouchUp && (
                        <div className="mt-2">
                            <p className="text-xs text-fg-subtle mb-1">
                                <span className="text-fg-muted">
                                    Most logos whiten correctly — you can skip this.
                                </span>{' '}
                                Only if a part came out the wrong shade (a black area that should be
                                white, or vice-versa), brush over just those spots to flip them.
                                Everything you don&apos;t paint is left exactly as shown. Applies to
                                the preview and the saved poster.
                            </p>
                            <div className="bg-black rounded p-1 inline-block max-w-full">
                                <BrushMask
                                    imageUrl={touchUpUrl}
                                    brushSize={10}
                                    onMaskChange={onFlipMask}
                                    initialMask={flipMask}
                                />
                            </div>
                        </div>
                    )}
                </div>
            )}
            {showControls && (
                <p className="mt-2 text-xs text-fg-subtle">
                    Whitened, trimmed and placed on the CL2K guides automatically — it moves live in
                    the preview as you drag.
                    {onScale && (
                        <>
                            {' '}
                            Size 100% = the 700px recommended guide box; the 800px line is the
                            template’s suggested max (a guideline, not enforced).
                        </>
                    )}
                    {onYOffset && (
                        <>
                            {' '}
                            Position 0 = the template’s logo-bottom guide (where finished CL2K
                            posters sit); negative moves the logo up, positive down.
                        </>
                    )}{' '}
                    {((onScale && Math.round((scale ?? 1) * 100) !== 100) ||
                        (onYOffset && (yOffset ?? 0) !== 0)) && (
                        <button
                            type="button"
                            onClick={() => {
                                if (onScale) onScale(1);
                                if (onYOffset) onYOffset(0);
                            }}
                            className="text-fg underline hover:no-underline"
                        >
                            Reset to CL2K defaults
                        </button>
                    )}
                </p>
            )}
        </div>
    );
};
