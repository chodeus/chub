import React, { useCallback, useMemo, useRef, useState } from 'react';

import { Button } from '../../components/ui/index.js';
import {
    CONTROL_RANGES,
    vPosToFrac,
    fracToVPos,
    coverKeep,
    framedKeep,
    vPosBounds,
    clampToBounds,
    vPosTip,
} from './cl2kGeometry.js';

const clamp01 = v => Math.max(0, Math.min(1, v));

/**
 * Drag a 2:3 crop box over the wide backdrop to choose what stays in frame.
 * The box mirrors exactly what the backend keeps: the largest 2:3 rectangle that
 * fits the backdrop, positioned by the focal point. Everything outside is dimmed.
 * Reports focus_x (0..1) and v_pos (-1..1, 0 = centred) so /preview + /generate
 * crop the same way. Drag anywhere on the image to move the focal point.
 */
// Two framing modes:
//  - "cover" (Fill): drag a focal point; a fixed 2:3 box scales up + crops to fill
//    the canvas. Best when the subject already fills a ~2:3 region.
//  - "fit" (Fit): drag a free-form rectangle around the subjects; that region is
//    scaled DOWN to the canvas width and black-padded at the bottom, so subjects
//    spread across a wide backdrop all stay in frame (the artist technique). The
//    black band is the CL2K gradient/logo zone.
const FULL_CROP = { x: 0, y: 0, w: 1, h: 1 };

const FRAMING_HELP = {
    cover: 'Drag on the photo to choose what stays in the 2:3 crop — the dimmed area is cut. Dragging only pans inside the photo, so when the crop already fills its height (any backdrop wider than 2:3 at 1x) the drag is horizontal only. Vertical position slides the framing at the same size: 0 is centred, and its positive half continues past the photo’s bottom edge, flowing real artwork down into the gradient (no AI). Negative needs source above the crop — raise Zoom past 1x, or use a backdrop taller than 2:3.',
    fit: 'Drag a box around the subjects: that region shrinks to the poster width (use Zoom to enlarge it), sky is extended above, and the bottom fades to black into the logo zone. The mock shows where it lands.',
    extend: 'Drag a box around the subjects (use Zoom to enlarge them): the empty bottom is filled by AI on Generate. The mock shows the free edge-extend placeholder until then.',
};

export const CropFramer = ({
    imageUrl,
    fitMode,
    setFitMode,
    crop,
    setCrop,
    focusX,
    vPos,
    zoom,
    mirror,
    setMirror,
    onChange,
    // Natural aspect ratio (h/w) of the backdrop, owned by the parent: the
    // Vertical position slider's real travel depends on it, and it must not be
    // measured twice. Display-size independent, so the overlay/drag math stays
    // correct when layout resizes the displayed image without a reload.
    ratio,
    onRatio,
    // Compact = the right-rail placement: no nested card chrome, image fills
    // the rail width. The big center preview is the result view.
    compact = false,
}) => {
    const wrapRef = useRef(null);
    const dragging = useRef(false);
    const anchor = useRef(null); // box-draw anchor (normalized)
    const priorCrop = useRef(null); // crop to restore if the drag draws nothing usable
    // Both "fit" and "extend" use the free-form keep-region box; only "cover" uses
    // the focal-point 2:3 box.
    const isBox = fitMode === 'fit' || fitMode === 'extend';

    // Cover-mode 2:3 box positioned by the focal point (fractions of the image).
    const coverRect = useMemo(() => {
        if (!ratio) return null;
        const { wF, hF, band } = coverKeep(ratio, zoom);
        const leftF = Math.max(0, Math.min(focusX - wF / 2, 1 - wF));
        // Positive v_pos can pan past the source into the edge-extended band that
        // lands in the gradient; that band isn't on this image, so the box stops
        // at the real bottom edge rather than drawing a region that doesn't exist.
        const topF = Math.max(0, Math.min(vPosToFrac(vPos, hF, band) - hF / 2, 1 - hF));
        return { left: leftF, top: topF, w: wF, h: hF, band };
    }, [ratio, focusX, vPos, zoom]);

    // Box-mode kept-region from the normalized crop (already fractions).
    const boxRect = useMemo(() => {
        if (!isBox) return null;
        const c = crop || FULL_CROP;
        return { left: c.x, top: c.y, w: c.w, h: c.h };
    }, [isBox, crop]);

    const pointFromEvent = useCallback(e => {
        const el = wrapRef.current;
        if (!el) return null;
        const r = el.getBoundingClientRect();
        if (!r.width || !r.height) return null;
        const cx = (e.touches?.[0]?.clientX ?? e.clientX) - r.left;
        const cy = (e.touches?.[0]?.clientY ?? e.clientY) - r.top;
        return { nx: clamp01(cx / r.width), ny: clamp01(cy / r.height) };
    }, []);

    const down = useCallback(
        e => {
            e.preventDefault();
            const p = pointFromEvent(e);
            if (!p) return;
            // Unmeasured image: fracToVPos already refuses, but focusX would still
            // move — invisibly, then the crop jumps once onLoad reports the ratio.
            if (!ratio && !isBox) return;
            dragging.current = true;
            if (isBox) {
                // Don't write the crop yet: a click that never moves must leave
                // the existing crop alone, not zero it for `up` to widen.
                anchor.current = p;
                priorCrop.current = crop;
            } else {
                const vp = fracToVPos(p.ny, coverRect?.h, coverRect?.band);
                onChange(p.nx, vp === null ? vPos : vp);
            }
        },
        [isBox, pointFromEvent, onChange, crop, coverRect, vPos, ratio]
    );
    const moveEvt = useCallback(
        e => {
            if (!dragging.current) return;
            if (!ratio && !isBox) return;
            const p = pointFromEvent(e);
            if (!p) return;
            if (isBox && anchor.current) {
                const a = anchor.current;
                setCrop({
                    x: Math.min(a.nx, p.nx),
                    y: Math.min(a.ny, p.ny),
                    w: Math.abs(p.nx - a.nx),
                    h: Math.abs(p.ny - a.ny),
                });
            } else if (!isBox) {
                const vp = fracToVPos(p.ny, coverRect?.h, coverRect?.band);
                onChange(p.nx, vp === null ? vPos : vp);
            }
        },
        [isBox, pointFromEvent, onChange, setCrop, coverRect, vPos, ratio]
    );
    const up = useCallback(() => {
        // A tiny accidental box reverts to the crop it replaced (whole image if
        // there wasn't one) — a slip must not silently re-frame the poster.
        if (isBox && dragging.current && crop && (crop.w < 0.05 || crop.h < 0.05))
            setCrop(priorCrop.current || FULL_CROP);
        dragging.current = false;
        anchor.current = null;
        priorCrop.current = null;
    }, [isBox, crop, setCrop]);

    const selectBox = useCallback(
        mode => {
            setFitMode(mode);
            if (!crop) setCrop(FULL_CROP);
        },
        [setFitMode, crop, setCrop]
    );

    const activeRect = isBox ? boxRect : coverRect;

    // The reset button ("Whole image" / "Center") is a no-op when the framing is
    // already at its default — disable it then and explain what to do instead via
    // a tooltip, so it reads as state rather than a dead control.
    const cropIsWhole = !crop || (crop.x === 0 && crop.y === 0 && crop.w === 1 && crop.h === 1);
    const focusIsCentered = focusX === 0.5 && (vPos ?? 0) === 0;
    const resetAtDefault = isBox ? cropIsWhole : focusIsCentered;
    const resetTip = resetAtDefault
        ? isBox
            ? 'Drag on the photo to crop a region'
            : 'Drag on the photo to set the focal point'
        : isBox
          ? 'Reset the crop to the whole image'
          : 'Re-centre the focal point and vertical position';

    return (
        <div
            className={
                compact ? 'flex flex-col gap-2' : 'bg-surface border border-border rounded-lg p-3'
            }
        >
            <div className="flex items-center justify-between gap-2 mb-2 flex-wrap">
                {!compact && <h3 className="text-sm font-medium text-fg">Crop framing</h3>}
                <div className="flex items-center gap-1 flex-wrap">
                    <Button
                        onClick={() => setFitMode('cover')}
                        variant={fitMode === 'cover' ? 'primary' : 'secondary'}
                        size="small"
                    >
                        Fill
                    </Button>
                    <Button
                        onClick={() => selectBox('fit')}
                        variant={fitMode === 'fit' ? 'primary' : 'secondary'}
                        size="small"
                    >
                        Fit
                    </Button>
                    <Button
                        onClick={() => selectBox('extend')}
                        variant={fitMode === 'extend' ? 'primary' : 'secondary'}
                        size="small"
                    >
                        Extend (AI)
                    </Button>
                    {/* The photo below stays unmirrored on purpose: the crop box and
                        the AI mask are both in source space. Only the render flips. */}
                    <Button
                        onClick={() => setMirror(!mirror)}
                        variant={mirror ? 'primary' : 'secondary'}
                        icon="flip"
                        size="small"
                        aria-pressed={mirror}
                        title="Flip the artwork horizontally (the logo and label stay as they are)"
                    >
                        Mirror
                    </Button>
                    {/* Span wrapper carries the tooltip: a disabled <button>
                        doesn't reliably fire native title tooltips cross-browser. */}
                    <span title={resetTip} className="inline-flex">
                        <Button
                            onClick={() => (isBox ? setCrop(FULL_CROP) : onChange(0.5, 0))}
                            variant="secondary"
                            icon={isBox ? 'crop_free' : 'filter_center_focus'}
                            size="small"
                            disabled={resetAtDefault}
                        >
                            {isBox ? 'Whole image' : 'Center'}
                        </Button>
                    </span>
                </div>
            </div>
            <p className="text-xs text-fg-subtle mb-2">
                {FRAMING_HELP[fitMode] || FRAMING_HELP.cover}
            </p>
            {/* Zoom / Vertical position sliders moved to the right-column FRAMING
                group so they are always visible (the canvas math below still reads
                zoom/vPos). */}
            <div className={compact ? '' : 'flex gap-3 items-start'}>
                <div
                    ref={wrapRef}
                    /* touch-none: React registers touchmove passively, so the
                       handler's preventDefault can't stop the page scrolling
                       under a drag — CSS has to. */
                    className={`relative leading-none select-none overflow-hidden rounded cursor-crosshair touch-none ${
                        compact ? 'block w-full' : 'inline-block min-w-0'
                    }`}
                    onMouseDown={down}
                    onMouseMove={moveEvt}
                    onMouseUp={up}
                    onMouseLeave={up}
                    onTouchStart={down}
                    onTouchMove={moveEvt}
                    onTouchEnd={up}
                >
                    <img
                        src={imageUrl}
                        alt="Crop framing"
                        onLoad={e =>
                            onRatio(
                                e.target.naturalWidth
                                    ? e.target.naturalHeight / e.target.naturalWidth
                                    : null
                            )
                        }
                        className="block max-w-full"
                        draggable={false}
                    />
                    {activeRect && (
                        <div
                            className="absolute border-2 border-primary"
                            style={{
                                left: `${activeRect.left * 100}%`,
                                top: `${activeRect.top * 100}%`,
                                width: `${activeRect.w * 100}%`,
                                height: `${activeRect.h * 100}%`,
                                boxShadow: '0 0 0 9999px rgba(0,0,0,0.5)',
                                pointerEvents: 'none',
                            }}
                        />
                    )}
                </div>
            </div>
        </div>
    );
};

// Zoom + Vertical-position sliders for the asset framers (Background / Square),
// surfaced in the right-column FRAMING group to mirror the Poster tab. The frame
// itself (fit tabs + drag-to-pan) stays in the center SquareFramer; these drive
// the same zoom / vPos state, so they stay in sync with a drag.
export const FramingSliders = ({
    zoom,
    setZoom,
    vPos,
    setVPos,
    vPosLimits = null,
    frameLabel = 'frame',
}) => {
    const lim = vPosLimits || { min: CONTROL_RANGES.vPos.min, max: 1, dead: false };
    return (
        <>
            <div>
                <div className="flex justify-between mb-1.5">
                    <span className="text-sm text-fg-muted">Zoom</span>
                    <span className="font-mono text-xs text-fg-subtle">
                        {(zoom ?? 1).toFixed(2)}×
                    </span>
                </div>
                <input
                    type="range"
                    min="0.5"
                    max="3"
                    step="0.05"
                    value={zoom ?? 1}
                    onChange={e => setZoom(Number(e.target.value))}
                    className="w-full"
                />
            </div>
            <div title={vPosTip(lim, { frame: frameLabel })}>
                <div className="flex justify-between mb-1.5">
                    <span className={`text-sm ${lim.dead ? 'text-fg-subtle' : 'text-fg-muted'}`}>
                        Vertical position
                    </span>
                    <span className="font-mono text-xs text-fg-subtle">
                        {lim.dead ? '—' : Math.round((vPos ?? 0) * 100)}
                    </span>
                </div>
                <input
                    type="range"
                    min={lim.min}
                    max={lim.dead ? 1 : lim.max}
                    step="0.01"
                    value={vPos ?? 0}
                    disabled={lim.dead}
                    onChange={e => setVPos(Number(e.target.value))}
                    className="w-full disabled:opacity-40"
                />
            </div>
        </>
    );
};

// Vertical/zoom framing state for the asset framers, with v_pos kept inside the
// travel the frame really has at this source ratio (see vPosBounds). Raising a
// range input's `min` past its value moves the thumb WITHOUT firing onChange, so
// every setter that can shrink the range re-clamps here rather than in an effect.
export const useAssetFraming = aspect => {
    const [vPos, setVPos] = useState(0);
    // Flips the rendered art only — the framer below keeps showing the source.
    const [mirror, setMirror] = useState(false);
    const [fitMode, setFitModeRaw] = useState('cover'); // cover (fill) | fit (contain)
    const [zoom, setZoomRaw] = useState(1);
    const [srcRatio, setSrcRatio] = useState(null); // measured from the source image
    const boundsFor = useCallback(
        (mode, ratio, z) =>
            ratio
                ? vPosBounds(framedKeep(ratio, z, aspect, mode).hF)
                : { min: CONTROL_RANGES.vPos.min, max: 1, dead: false },
        [aspect]
    );
    const vPosLimits = useMemo(
        () => boundsFor(fitMode, srcRatio, zoom),
        [boundsFor, fitMode, srcRatio, zoom]
    );
    const setZoom = useCallback(
        z => {
            setZoomRaw(z);
            setVPos(v => clampToBounds(v, boundsFor(fitMode, srcRatio, z)));
        },
        [boundsFor, fitMode, srcRatio]
    );
    const setFitMode = useCallback(
        mode => {
            setFitModeRaw(mode);
            setVPos(v => clampToBounds(v, boundsFor(mode, srcRatio, zoom)));
        },
        [boundsFor, srcRatio, zoom]
    );
    const onSrcRatio = useCallback(
        r => {
            setSrcRatio(r);
            setVPos(v => clampToBounds(v, boundsFor(fitMode, r, zoom)));
        },
        [boundsFor, fitMode, zoom]
    );
    return {
        vPos,
        setVPos,
        fitMode,
        setFitMode,
        zoom,
        setZoom,
        mirror,
        setMirror,
        srcRatio,
        onSrcRatio,
        vPosLimits,
    };
};

// Drag a 1:1 cover-crop box over the source art to choose what fills the square.
export const SquareFramer = ({
    imageUrl,
    focusX,
    vPos,
    onChange,
    fitMode,
    setFitMode,
    zoom,
    setZoom,
    mirror,
    setMirror,
    aspect = 1, // target frame h/w: 1 = square, 9/16 = background art
    title = 'Crop to square',
    frameName = '1:1 square',
    ratio, // natural h/w, owned by the panel (the vPos slider's range needs it)
    onRatio,
}) => {
    const wrapRef = useRef(null);
    const dragging = useRef(false);
    // The kept region (fraction of the source shown in the target frame) under the
    // current Fill/Fit + zoom — mirrors render_framed_art's scale+pan maths.
    const rect = useMemo(() => {
        if (!ratio) return null;
        const { wF, hF } = framedKeep(ratio, zoom, aspect, fitMode);
        return {
            left: Math.max(0, Math.min(focusX - wF / 2, 1 - wF)),
            top: Math.max(0, Math.min(vPosToFrac(vPos, hF) - hF / 2, 1 - hF)),
            w: wF,
            h: hF,
        };
    }, [ratio, focusX, vPos, fitMode, zoom, aspect]);
    const segCls = on =>
        `px-2.5 py-1 text-sm rounded-md border ${
            on
                ? 'bg-primary text-on-color border-primary'
                : 'bg-surface text-fg-muted border-border hover:border-primary'
        }`;
    const point = useCallback(e => {
        const el = wrapRef.current;
        if (!el) return null;
        const r = el.getBoundingClientRect();
        if (!r.width || !r.height) return null;
        const cx = (e.touches?.[0]?.clientX ?? e.clientX) - r.left;
        const cy = (e.touches?.[0]?.clientY ?? e.clientY) - r.top;
        return { nx: clamp01(cx / r.width), ny: clamp01(cy / r.height) };
    }, []);
    const down = useCallback(
        e => {
            e.preventDefault();
            if (!ratio) return; // see CropFramer: focusX would move before measurement
            dragging.current = true;
            const p = point(e);
            // ny is a 0..1 fraction of the image; vPos is -1..1 centred on 0, and
            // null means the frame fills the height — pan nothing, keep the slider.
            if (!p) return;
            const vp = fracToVPos(p.ny, rect?.h);
            onChange(p.nx, vp === null ? vPos : vp);
        },
        [point, onChange, rect, vPos, ratio]
    );
    const move = useCallback(
        e => {
            if (!dragging.current || !ratio) return;
            const p = point(e);
            if (!p) return;
            const vp = fracToVPos(p.ny, rect?.h);
            onChange(p.nx, vp === null ? vPos : vp);
        },
        [point, onChange, rect, vPos, ratio]
    );
    const up = useCallback(() => {
        dragging.current = false;
    }, []);
    return (
        <div className="bg-surface border border-border rounded-lg p-3">
            <div className="flex items-center justify-between mb-2">
                <h3 className="text-sm font-medium text-fg">{title}</h3>
                <div className="flex items-center gap-1">
                    <button
                        type="button"
                        className={segCls(fitMode !== 'fit')}
                        onClick={() => setFitMode('cover')}
                    >
                        Fill
                    </button>
                    <button
                        type="button"
                        className={segCls(fitMode === 'fit')}
                        onClick={() => setFitMode('fit')}
                    >
                        Fit
                    </button>
                    {/* The photo below stays unmirrored: the drag picks a region of
                        the SOURCE, and only the rendered art is flipped. */}
                    <Button
                        onClick={() => setMirror(!mirror)}
                        variant={mirror ? 'primary' : 'secondary'}
                        icon="flip"
                        size="small"
                        aria-pressed={mirror}
                        title="Flip the artwork horizontally"
                    >
                        Mirror
                    </Button>
                    <Button
                        onClick={() => {
                            onChange(0.5, 0);
                            setZoom(1);
                        }}
                        variant="secondary"
                        icon="filter_center_focus"
                        size="small"
                    >
                        Reset
                    </Button>
                </div>
            </div>
            <p className="text-xs text-fg-subtle mb-2">
                {fitMode === 'fit'
                    ? 'Fit shows the whole image on black. Zoom (in the Framing panel) fills more; drag to pan when zoomed.'
                    : `Fill crops to the ${frameName} — drag to choose what stays. Zoom (in the Framing panel) punches in tighter.`}
            </p>
            <div
                ref={wrapRef}
                /* touch-none — see CropFramer: passive touchmove means the drag
                   can only be kept from scrolling the page in CSS. */
                className="relative inline-block leading-none select-none overflow-hidden rounded cursor-crosshair max-w-full touch-none"
                onMouseDown={down}
                onMouseMove={move}
                onMouseUp={up}
                onMouseLeave={up}
                onTouchStart={down}
                onTouchMove={move}
                onTouchEnd={up}
            >
                <img
                    src={imageUrl}
                    alt={title}
                    onLoad={e =>
                        onRatio(
                            e.target.naturalWidth
                                ? e.target.naturalHeight / e.target.naturalWidth
                                : null
                        )
                    }
                    className="block max-w-full"
                    draggable={false}
                />
                {rect && (
                    <div
                        className="absolute border-2 border-primary"
                        style={{
                            left: `${rect.left * 100}%`,
                            top: `${rect.top * 100}%`,
                            width: `${rect.w * 100}%`,
                            height: `${rect.h * 100}%`,
                            boxShadow: '0 0 0 9999px rgba(0,0,0,0.5)',
                            pointerEvents: 'none',
                        }}
                    />
                )}
            </div>
        </div>
    );
};
