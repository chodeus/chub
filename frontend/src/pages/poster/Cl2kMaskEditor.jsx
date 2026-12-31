import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router';

import { LoadingButton } from '../../components/ui/index.js';
import { aiUnavailableReason, lamaDetectReady } from './cl2kHelpers.js';

export const AiPanel = ({
    config,
    removeText,
    setRemoveText,
    brushSize,
    setBrushSize,
    backdropUrl,
    mask,
    onMaskChange,
    hasMask,
    aiBusy,
    onSendToAi,
    aiPrompt,
    setAiPrompt,
    onDetectText,
    onTightenText,
}) => {
    // UI-only: the large pop-out mask editor (mock cl2k-09). Reuses the same
    // BrushMask + onMaskChange pipeline — no new mask handlers. Both the inline
    // and pop-out canvases seed from the current `mask`, and the inline one is
    // keyed on modalOpen so it remounts (and re-seeds from the updated mask) when
    // the pop-out closes — strokes carry both ways.
    const [modalOpen, setModalOpen] = useState(false);
    const provider = config?.ai_provider || 'none';
    // Gates the Send to AI button so it doesn't silently no-op.
    const aiBlock = aiUnavailableReason(config);
    // Withheld unless the sidecar can serve it; Tighten stays on — it is local.
    const detectText = lamaDetectReady(config) ? onDetectText : null;
    return (
        <>
            <div className="bg-surface border border-border rounded-lg p-3 flex flex-col gap-3">
                <label className="flex items-center gap-2 text-sm text-fg font-medium">
                    <input
                        type="checkbox"
                        checked={removeText}
                        onChange={e => setRemoveText(e.target.checked)}
                    />
                    Remove text with AI
                </label>
                <p className="text-xs text-fg-subtle">
                    Provider: <span className="text-fg-muted">{provider}</span>. OpenAI re-imagines
                    the whole image — brush a mask over just the text to keep faces/art intact. Set
                    the provider/key in{' '}
                    <Link
                        to="/settings/modules/cl2k_maker"
                        className="text-fg underline hover:no-underline"
                    >
                        Module Settings
                    </Link>
                    .
                </p>
                {removeText && aiBlock && <div className="text-xs text-warning">{aiBlock}</div>}
                {removeText && (
                    <>
                        <label className="flex items-center gap-2 text-sm text-fg-muted">
                            <span className="w-20">Brush</span>
                            <input
                                type="range"
                                min="4"
                                max="60"
                                value={brushSize}
                                onChange={e => setBrushSize(Number(e.target.value))}
                                className="flex-1"
                            />
                            <span className="w-10 text-right">{brushSize}px</span>
                        </label>
                        {backdropUrl ? (
                            <BrushMask
                                key={modalOpen ? 'inline-modal-open' : 'inline-modal-closed'}
                                imageUrl={backdropUrl}
                                brushSize={brushSize}
                                onMaskChange={onMaskChange}
                                initialMask={mask}
                                onDetectText={detectText}
                                onTightenText={onTightenText}
                            />
                        ) : (
                            <div className="text-xs text-fg-subtle">
                                Select a backdrop to brush a mask over.
                            </div>
                        )}
                        {backdropUrl && (
                            <button
                                type="button"
                                onClick={() => setModalOpen(true)}
                                className="self-start inline-flex items-center gap-1.5 h-[30px] px-[11px] rounded-[7px] text-xs font-semibold border border-border bg-surface-elevated text-fg-muted transition-colors hover:border-border-light"
                            >
                                <span className="material-symbols-outlined text-[15px]">
                                    open_in_full
                                </span>
                                Open large editor
                            </button>
                        )}
                        {backdropUrl && (
                            <>
                                {provider !== 'lama_sidecar' && (
                                    <label className="flex flex-col gap-1 text-sm text-fg-muted">
                                        <span>AI prompt (defaults to module settings)</span>
                                        <textarea
                                            value={aiPrompt}
                                            onChange={e => setAiPrompt(e.target.value)}
                                            rows={2}
                                            className="bg-surface border border-border rounded px-2 py-1 text-sm text-fg"
                                        />
                                    </label>
                                )}
                                <LoadingButton
                                    onClick={onSendToAi}
                                    loading={aiBusy}
                                    disabled={!hasMask || !!aiBlock}
                                    icon="auto_fix_high"
                                >
                                    Send to AI — erase masked text
                                </LoadingButton>
                                <p className="text-xs text-fg-subtle">
                                    Erases the brushed text and updates the preview, so you see the
                                    result before you Generate &amp; save. This is the only step
                                    that uses AI credits.
                                </p>
                            </>
                        )}
                    </>
                )}
            </div>
            {/* Large pop-out mask editor (mock cl2k-09). Reuses the same BrushMask +
            onMaskChange pipeline at a bigger size — both canvases seed from the
            shared `mask`, so strokes carry between the inline brush and the pop-out. */}
            {modalOpen && backdropUrl && (
                <div
                    onClick={() => setModalOpen(false)}
                    className="fixed inset-0 z-modal flex items-center justify-center p-8 bg-black/80 backdrop-blur-sm"
                >
                    <div
                        onClick={e => e.stopPropagation()}
                        className="w-[min(1080px,94vw)] max-h-[90vh] bg-bg border border-border rounded-[16px] shadow-2xl flex flex-col overflow-hidden"
                    >
                        <div className="flex items-center gap-3 px-5 py-4 border-b border-border">
                            <span className="font-display text-base font-semibold text-fg">
                                AI text removal
                            </span>
                            <span className="font-mono text-xs text-fg-subtle">
                                {provider} · inpaint
                            </span>
                            <button
                                type="button"
                                onClick={() => setModalOpen(false)}
                                className="ml-auto inline-flex items-center gap-1.5 h-[30px] px-[11px] rounded-[7px] text-xs font-semibold border border-border bg-surface-elevated text-fg-muted transition-colors hover:border-border-light"
                            >
                                <span className="material-symbols-outlined text-[15px]">close</span>
                                Close
                            </button>
                        </div>
                        <div className="grid grid-cols-1 md:grid-cols-[minmax(0,1fr)_268px] min-h-0 flex-1">
                            <div className="flex items-center justify-center p-6 bg-black/40 min-h-[360px] overflow-auto">
                                <div className="max-w-full">
                                    <BrushMask
                                        imageUrl={backdropUrl}
                                        brushSize={brushSize}
                                        onMaskChange={onMaskChange}
                                        initialMask={mask}
                                        imgClassName="max-h-[calc(90vh_-_11rem)]"
                                        onDetectText={detectText}
                                        onTightenText={onTightenText}
                                    />
                                </div>
                            </div>
                            <div className="border-l border-border p-5 flex flex-col gap-4 overflow-y-auto">
                                <p className="text-xs leading-relaxed text-fg-muted">
                                    Brush over every title, logo and watermark you want gone. The
                                    masked region is sent to the AI inpainter with your prompt.
                                </p>
                                <label className="flex items-center gap-2 text-sm text-fg-muted">
                                    <span className="w-20">Brush size</span>
                                    <input
                                        type="range"
                                        min="4"
                                        max="80"
                                        value={brushSize}
                                        onChange={e => setBrushSize(Number(e.target.value))}
                                        className="flex-1"
                                    />
                                    <span className="w-10 text-right font-mono text-xs text-fg-subtle">
                                        {brushSize}px
                                    </span>
                                </label>
                                {provider !== 'lama_sidecar' && (
                                    <label className="flex flex-col gap-1 text-sm text-fg-muted">
                                        <span>AI prompt</span>
                                        <textarea
                                            value={aiPrompt}
                                            onChange={e => setAiPrompt(e.target.value)}
                                            rows={3}
                                            className="bg-surface border border-border rounded px-2 py-1 text-sm text-fg"
                                        />
                                    </label>
                                )}
                                {aiBlock && <div className="text-xs text-warning">{aiBlock}</div>}
                                <div className="flex-1" />
                                <LoadingButton
                                    onClick={onSendToAi}
                                    loading={aiBusy}
                                    disabled={!hasMask || !!aiBlock}
                                    icon="auto_fix_high"
                                >
                                    Send to AI
                                </LoadingButton>
                            </div>
                        </div>
                    </div>
                </div>
            )}
        </>
    );
};

// Long-edge cap for the brush canvas backing store — full 4K backing would cost
// ~33MB RGBA per mounted canvas (inline + pop-out), and the backend resizes the
// mask to the image anyway.
const MASK_BACKING_MAX = 2048;
// Half-opaque pixels needed before a mask counts as live — below this it is
// anti-aliasing left by an erase, not a stroke.
const MASK_MIN_SOLID_PX = 4;

/**
 * Brush a white-on-black mask over the backdrop. White = remove. The canvas
 * backing store holds opaque white strokes on a transparent background; CSS
 * opacity only dims the display, so toDataURL still yields a clean mask that the
 * backend resizes to the backdrop and feeds to the AI inpainter.
 */
export const BrushMask = ({
    imageUrl,
    brushSize,
    onMaskChange,
    initialMask = null,
    imgClassName = '',
    onDetectText = null,
    onTightenText = null,
}) => {
    const canvasRef = useRef(null);
    const imgRef = useRef(null);
    const drawing = useRef(false);
    // Backing px per CSS px (refreshed from the live rect on every pointer
    // mapping) — pointer coords and the brush radius both scale by it, so the
    // on-screen brush feels identical at any backing resolution.
    const displayScale = useRef(1);
    // Rendered img box in CSS px. The inline-block wrapper's shrink-to-fit
    // width comes from the image's INTRINSIC width clamped by the pane, and a
    // max-height on the img (the pop-out editors) narrows the rendered image
    // WITHOUT re-shrinking the wrapper — so an inset-0 canvas ends up wider
    // than the poster and every mask lands shifted on the real image. Size the
    // canvas to the img's measured box instead of the wrapper.
    const [overlaySize, setOverlaySize] = useState(null);
    const [detecting, setDetecting] = useState(false);
    const [tightening, setTightening] = useState(false);

    useEffect(() => {
        const img = imgRef.current;
        if (!img || typeof ResizeObserver === 'undefined') return undefined;
        const ro = new ResizeObserver(() => {
            const r = img.getBoundingClientRect();
            if (r.width && r.height) setOverlaySize({ w: r.width, h: r.height });
        });
        ro.observe(img);
        return () => ro.disconnect();
    }, []);
    // Brush footprint: round (soft, default) or square (sharp corners — handy for
    // erasing straight logo edges). Purely a drawing concern, kept local here so
    // every BrushMask instance gets the toggle for free.
    const [brushShape, setBrushShape] = useState('round');
    // Paint adds to the mask; erase subtracts from it (destination-out) — for
    // unmasking part of a Detect-text result instead of clearing the whole thing.
    const [brushMode, setBrushMode] = useState('paint');

    // Back the canvas with the image's NATIVE resolution (long edge capped) rather
    // than its CSS size, so the exported mask can hug edges the display grid can't
    // resolve — the element itself stays stretched over the image (w-full h-full),
    // so the UI is unchanged. Then re-paint any existing mask onto it so a
    // freshly-mounted instance (e.g. the pop-out editor, or the inline one after
    // the pop-out closes) shows the strokes already made. drawImage scales the
    // prior mask to this canvas, so backing-size differences are handled — and
    // emit() captures the union when painting continues.
    const sizeToImage = useCallback(
        img => {
            const c = canvasRef.current;
            if (!c) return;
            const nw = img.naturalWidth || img.clientWidth;
            const nh = img.naturalHeight || img.clientHeight;
            const cap = Math.min(1, MASK_BACKING_MAX / Math.max(nw, nh, 1));
            c.width = Math.max(1, Math.round(nw * cap));
            c.height = Math.max(1, Math.round(nh * cap));
            if (initialMask) {
                const m = new Image();
                m.onload = () => {
                    const ctx = c.getContext('2d');
                    ctx.drawImage(m, 0, 0, c.width, c.height);
                };
                m.src = initialMask.startsWith('data:')
                    ? initialMask
                    : `data:image/png;base64,${initialMask}`;
            }
        },
        [initialMask]
    );

    const pointFor = useCallback(e => {
        const c = canvasRef.current;
        const rect = c.getBoundingClientRect();
        displayScale.current = rect.width ? c.width / rect.width : 1;
        const clientX = e.touches?.[0]?.clientX ?? e.clientX;
        const clientY = e.touches?.[0]?.clientY ?? e.clientY;
        return {
            x: (clientX - rect.left) * (c.width / rect.width),
            y: (clientY - rect.top) * (c.height / rect.height),
        };
    }, []);

    const lastPoint = useRef(null);

    const stamp = useCallback(
        p => {
            const ctx = canvasRef.current.getContext('2d');
            ctx.globalCompositeOperation =
                brushMode === 'erase' ? 'destination-out' : 'source-over';
            ctx.fillStyle = '#ffffff';
            const r = brushSize * displayScale.current;
            if (brushShape === 'square') {
                ctx.fillRect(p.x - r, p.y - r, r * 2, r * 2);
            } else {
                ctx.beginPath();
                ctx.arc(p.x, p.y, r, 0, Math.PI * 2);
                ctx.fill();
            }
            ctx.globalCompositeOperation = 'source-over';
        },
        [brushSize, brushShape, brushMode]
    );

    const paint = useCallback(
        p => {
            // Interpolate from the previous point so a fast stroke leaves no gaps.
            const prev = lastPoint.current;
            if (prev) {
                const dist = Math.hypot(p.x - prev.x, p.y - prev.y);
                const r = brushSize * displayScale.current;
                const n = Math.ceil(dist / Math.max(r / 2, 1));
                for (let i = 1; i < n; i++) {
                    stamp({
                        x: prev.x + ((p.x - prev.x) * i) / n,
                        y: prev.y + ((p.y - prev.y) * i) / n,
                    });
                }
            }
            stamp(p);
            lastPoint.current = p;
        },
        [stamp, brushSize]
    );

    const emit = useCallback(() => {
        const c = canvasRef.current;
        // Erasing the last stroke away must report "no mask", not a blank PNG —
        // a blank mask still reads as a live mask (Send to AI erases nothing).
        if (brushMode === 'erase') {
            // Strokes stamp at full opacity, so a surviving one has a solid core.
            // Erasing over one leaves an anti-aliased rim instead — counting ANY
            // non-zero alpha called that a live mask, so erasing everything away
            // still armed Send to AI on a mask that erases nothing.
            const px = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
            let solid = 0;
            for (let i = 3; i < px.length && solid < MASK_MIN_SOLID_PX; i += 4) {
                if (px[i] >= 128) solid++;
            }
            if (solid < MASK_MIN_SOLID_PX) {
                onMaskChange(null);
                return;
            }
        }
        onMaskChange(c.toDataURL('image/png').split(',')[1]);
    }, [onMaskChange, brushMode]);

    const onDown = useCallback(
        e => {
            e.preventDefault();
            drawing.current = true;
            lastPoint.current = null;
            paint(pointFor(e));
        },
        [paint, pointFor]
    );
    const onMove = useCallback(
        e => {
            if (!drawing.current) return;
            paint(pointFor(e));
        },
        [paint, pointFor]
    );
    const onUp = useCallback(() => {
        if (!drawing.current) return;
        drawing.current = false;
        lastPoint.current = null;
        emit();
    }, [emit]);

    const clear = useCallback(() => {
        const c = canvasRef.current;
        c.getContext('2d').clearRect(0, 0, c.width, c.height);
        onMaskChange(null);
    }, [onMaskChange]);

    // Detect-text prefill: the endpoint returns a white-on-BLACK mask PNG, but the
    // canvas convention is opaque white on TRANSPARENT — pixel-convert through a
    // temp canvas (luminance → alpha) so the black background doesn't paint over
    // strokes already made, then composite it in ADDITIVELY and emit like a stroke.
    const runDetect = useCallback(async () => {
        if (!onDetectText || detecting) return;
        setDetecting(true);
        try {
            const maskPng = await onDetectText();
            const c = canvasRef.current;
            if (!maskPng || !c) return;
            const img = new Image();
            await new Promise((resolve, reject) => {
                img.onload = resolve;
                img.onerror = reject;
                img.src = maskPng.startsWith('data:')
                    ? maskPng
                    : `data:image/png;base64,${maskPng}`;
            });
            const t = document.createElement('canvas');
            t.width = c.width;
            t.height = c.height;
            const tctx = t.getContext('2d');
            tctx.drawImage(img, 0, 0, t.width, t.height);
            const d = tctx.getImageData(0, 0, t.width, t.height);
            const px = d.data;
            for (let i = 0; i < px.length; i += 4) {
                px[i + 3] = px[i] >= 128 ? 255 : 0;
                px[i] = 255;
                px[i + 1] = 255;
                px[i + 2] = 255;
            }
            tctx.putImageData(d, 0, 0);
            c.getContext('2d').drawImage(t, 0, 0);
            emit();
        } catch {
            /* onDetectText surfaces its own errors; a bad mask image just no-ops */
        } finally {
            setDetecting(false);
        }
    }, [onDetectText, detecting, emit]);

    // Tighten-to-letters: hand the CURRENT canvas (the brushed block) to the
    // backend, which colour-keys it down to the title strokes. Unlike detect
    // (additive), this REPLACES the mask — clear the canvas before painting the
    // returned white-on-BLACK PNG (same luminance → alpha convert as runDetect).
    // A null result means "kept your mask" (the parent already toasted).
    const runTighten = useCallback(async () => {
        if (!onTightenText || tightening) return;
        const c = canvasRef.current;
        if (!c) return;
        setTightening(true);
        try {
            const current = c.toDataURL('image/png');
            const maskPng = await onTightenText(current);
            if (!maskPng) return;
            const img = new Image();
            await new Promise((resolve, reject) => {
                img.onload = resolve;
                img.onerror = reject;
                img.src = maskPng.startsWith('data:')
                    ? maskPng
                    : `data:image/png;base64,${maskPng}`;
            });
            const t = document.createElement('canvas');
            t.width = c.width;
            t.height = c.height;
            const tctx = t.getContext('2d');
            tctx.drawImage(img, 0, 0, t.width, t.height);
            const d = tctx.getImageData(0, 0, t.width, t.height);
            const px = d.data;
            for (let i = 0; i < px.length; i += 4) {
                px[i + 3] = px[i] >= 128 ? 255 : 0;
                px[i] = 255;
                px[i + 1] = 255;
                px[i + 2] = 255;
            }
            tctx.putImageData(d, 0, 0);
            const ctx = c.getContext('2d');
            ctx.clearRect(0, 0, c.width, c.height); // REPLACE, not additive
            ctx.drawImage(t, 0, 0);
            emit();
        } catch {
            /* onTightenText surfaces its own errors; a bad mask image just no-ops */
        } finally {
            setTightening(false);
        }
    }, [onTightenText, tightening, emit]);

    return (
        <div className="flex flex-col gap-2">
            <div className="relative inline-block leading-none select-none">
                <img
                    ref={imgRef}
                    src={imageUrl}
                    alt="Backdrop to mask"
                    onLoad={e => sizeToImage(e.target)}
                    className={`block max-w-full rounded ${imgClassName}`}
                    draggable={false}
                />
                <canvas
                    ref={canvasRef}
                    className="absolute left-0 top-0 cursor-crosshair rounded"
                    style={{
                        opacity: 0.5,
                        touchAction: 'none',
                        width: overlaySize ? `${overlaySize.w}px` : '100%',
                        height: overlaySize ? `${overlaySize.h}px` : '100%',
                    }}
                    onMouseDown={onDown}
                    onMouseMove={onMove}
                    onMouseUp={onUp}
                    onMouseLeave={onUp}
                    onTouchStart={onDown}
                    onTouchMove={onMove}
                    onTouchEnd={onUp}
                />
            </div>
            <div className="flex flex-wrap items-center gap-2">
                <button
                    type="button"
                    onClick={clear}
                    className="inline-flex items-center self-start h-[30px] px-[11px] rounded-[7px] bg-surface-inset border border-border text-fg-muted text-xs font-semibold whitespace-nowrap transition-colors hover:border-border-light"
                >
                    Clear mask
                </button>
                {onDetectText && (
                    <button
                        type="button"
                        onClick={runDetect}
                        disabled={detecting}
                        className="inline-flex items-center self-start h-[30px] px-[11px] rounded-[7px] bg-surface-inset border border-border text-fg-muted text-xs font-semibold whitespace-nowrap transition-colors hover:border-border-light"
                    >
                        {detecting ? 'Detecting…' : 'Detect text'}
                    </button>
                )}
                {onTightenText && (
                    <button
                        type="button"
                        onClick={runTighten}
                        disabled={tightening}
                        title="Shrink the mask to just the title letters for a sharper AI erase"
                        className="inline-flex items-center self-start h-[30px] px-[11px] rounded-[7px] bg-surface-inset border border-border text-fg-muted text-xs font-semibold whitespace-nowrap transition-colors hover:border-border-light"
                    >
                        {tightening ? 'Tightening…' : 'Tighten to letters'}
                    </button>
                )}
                <div className="flex gap-1 p-0.5 rounded-[7px] bg-surface-inset border border-border">
                    {['paint', 'erase'].map(m => (
                        <button
                            key={m}
                            type="button"
                            aria-pressed={brushMode === m}
                            onClick={() => setBrushMode(m)}
                            title={
                                m === 'paint'
                                    ? 'Brush adds to the mask'
                                    : 'Brush removes from the mask — unmask text you want to keep'
                            }
                            className={`px-2.5 h-[26px] rounded-[5px] text-xs capitalize ${
                                brushMode === m
                                    ? 'bg-primary text-on-color font-semibold'
                                    : 'text-fg-muted hover:text-fg'
                            }`}
                        >
                            {m}
                        </button>
                    ))}
                </div>
                <div className="flex gap-1 p-0.5 rounded-[7px] bg-surface-inset border border-border">
                    {['round', 'square'].map(shape => (
                        <button
                            key={shape}
                            type="button"
                            aria-pressed={brushShape === shape}
                            onClick={() => setBrushShape(shape)}
                            className={`px-2.5 h-[26px] rounded-[5px] text-xs capitalize ${
                                brushShape === shape
                                    ? 'bg-primary text-on-color font-semibold'
                                    : 'text-fg-muted hover:text-fg'
                            }`}
                        >
                            {shape}
                        </button>
                    ))}
                </div>
            </div>
        </div>
    );
};

// Brush mask + adjustable size + a large pop-out editor (same pattern as the AI
// text-removal panel). Inline and pop-out canvases share the one `mask` via
// initialMask/onMaskChange; the inline one is keyed on modalOpen so it remounts
// and re-seeds from the updated mask when the pop-out closes — strokes carry both
// ways. ``bgStyle`` is the swatch behind the canvas (checkerboard for an eraser so
// transparency reads; black for a colour flip).
export const MaskBrushEditor = ({
    imageUrl,
    mask,
    onMaskChange,
    title,
    modalSubtitle = '',
    help = '',
    bgStyle,
    defaultBrush = 10,
}) => {
    const [modalOpen, setModalOpen] = useState(false);
    const [brushSize, setBrushSize] = useState(defaultBrush);
    const sizeSlider = (
        <label className="flex items-center gap-2 text-xs text-fg-muted">
            <span className="w-14">Brush</span>
            <input
                type="range"
                min="3"
                max="80"
                value={brushSize}
                onChange={e => setBrushSize(Number(e.target.value))}
                className="flex-1"
            />
            <span className="w-10 text-right font-mono text-xs text-fg-subtle">{brushSize}px</span>
        </label>
    );
    return (
        <>
            <div className="flex flex-col gap-2">
                {sizeSlider}
                <div className="rounded p-1 inline-block max-w-full" style={bgStyle}>
                    <BrushMask
                        key={modalOpen ? 'inline-modal-open' : 'inline-modal-closed'}
                        imageUrl={imageUrl}
                        brushSize={brushSize}
                        onMaskChange={onMaskChange}
                        initialMask={mask}
                    />
                </div>
                <button
                    type="button"
                    onClick={() => setModalOpen(true)}
                    className="self-start inline-flex items-center gap-1.5 h-[30px] px-[11px] rounded-[7px] text-xs font-semibold border border-border bg-surface-elevated text-fg-muted transition-colors hover:border-border-light"
                >
                    <span className="material-symbols-outlined text-[15px]">open_in_full</span>
                    Open large editor
                </button>
            </div>
            {modalOpen && imageUrl && (
                <div
                    onClick={() => setModalOpen(false)}
                    className="fixed inset-0 z-modal flex items-center justify-center p-8 bg-black/80 backdrop-blur-sm"
                >
                    <div
                        onClick={e => e.stopPropagation()}
                        className="w-[min(1080px,94vw)] max-h-[90vh] bg-bg border border-border rounded-[16px] shadow-2xl flex flex-col overflow-hidden"
                    >
                        <div className="flex items-center gap-3 px-5 py-4 border-b border-border">
                            <span className="font-display text-base font-semibold text-fg">
                                {title}
                            </span>
                            {modalSubtitle && (
                                <span className="font-mono text-xs text-fg-subtle">
                                    {modalSubtitle}
                                </span>
                            )}
                            <button
                                type="button"
                                onClick={() => setModalOpen(false)}
                                className="ml-auto inline-flex items-center gap-1.5 h-[30px] px-[11px] rounded-[7px] text-xs font-semibold border border-border bg-surface-elevated text-fg-muted transition-colors hover:border-border-light"
                            >
                                <span className="material-symbols-outlined text-[15px]">close</span>
                                Close
                            </button>
                        </div>
                        <div className="grid grid-cols-1 md:grid-cols-[minmax(0,1fr)_268px] min-h-0 flex-1">
                            <div className="flex items-center justify-center p-6 bg-black/40 min-h-[360px] overflow-auto">
                                <div className="rounded p-1 max-w-full" style={bgStyle}>
                                    <BrushMask
                                        imageUrl={imageUrl}
                                        brushSize={brushSize}
                                        onMaskChange={onMaskChange}
                                        initialMask={mask}
                                        imgClassName="max-h-[calc(90vh_-_11rem)]"
                                    />
                                </div>
                            </div>
                            <div className="border-l border-border p-5 flex flex-col gap-4 overflow-y-auto">
                                {help && (
                                    <p className="text-xs leading-relaxed text-fg-muted">{help}</p>
                                )}
                                {sizeSlider}
                            </div>
                        </div>
                    </div>
                </div>
            )}
        </>
    );
};
