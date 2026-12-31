// Mirrors _place_logo (logo box) and _cover_resize (crop) in
// backend/util/cl2k/renderer.py. All px are on the locked 1000×1500 canvas.
export const CL2K_CANVAS_W = 1000;
export const CL2K_CANVAS_H = 1500;
// Bottom baselines verified against the PSDs in refs/ (template + finished
// posters all bottom-align their LOGO layer at exactly these guides).
export const CL2K_LOGO_BASELINE_MAIN = 1352; // geo.MAIN_LOGO_BOTTOM ("Main Logo Bottom")
export const CL2K_LOGO_BASELINE_COLLECTION = 1319; // geo.COLLECTION_LOGO_BOTTOM
const CL2K_LOGO_WIDTH_MAX = 800; // geo.LOGO_WIDTH_MAX (guide line, not a clamp)
export const CL2K_LOGO_ZONE_TOP = 1100; // geo.LOGO_ZONE_TOP ("Main Logo Height")
export const CL2K_BORDER_WIDTH = 25; // geo.BORDER_WIDTH (PSD stroke, Style=Inside)
// Slider/clamp ranges: keep in sync with backend/util/cl2k/geometry.py, which validates
// requests against the same numbers.
export const CONTROL_RANGES = {
    logoScale: { min: 0.25, max: 3 }, // geo.LOGO_SCALE_MIN/MAX
    logoYOffset: { min: -600, max: 200 }, // geo.LOGO_Y_OFFSET_MIN/MAX
    zoom: { min: 0.5, max: 3 }, // geo.ZOOM_MIN/MAX
    vPos: { min: -1, max: 1 }, // geo.V_POS_MIN/MAX — 0 = centred
};

const clampVPos = v =>
    Math.max(CONTROL_RANGES.vPos.min, Math.min(Number(v) || 0, CONTROL_RANGES.vPos.max));

// v_pos (-1..1, 0 = centred) → the 0..1 source fraction the crop boxes use; `hF` = kept
// height. NOT symmetric in cover mode: down also pans the extend `band`.
const COVER_EXTEND_BAND = 0.3; // renderer._cover_resize: black_allow = 0.30 * CANVAS_H
const vPosClampHF = hF => Math.min(1, Math.max(0, hF || 0));
const vPosTravelUp = hF => (1 - vPosClampHF(hF)) / 2;
const vPosTravelDown = (hF, band = 0) => vPosTravelUp(hF) + band * vPosClampHF(hF);
export const vPosToFrac = (vPos, hF, band = 0) => {
    const v = clampVPos(vPos);
    return 0.5 + v * (v < 0 ? vPosTravelUp(hF) : vPosTravelDown(hF, band));
};
// Inverse, for a drag: clamped to travel ON the image, so `band` is left to the slider.
// null = no source travel: the caller must keep the user's v_pos.
const VPOS_TRAVEL_EPS = 1e-4; // sub-pixel travel is no travel (a near-2:3 source)
export const fracToVPos = (frac, hF, band = 0) => {
    // Unmeasured box (ratio not loaded): hF is undefined, which clamps to 0 and
    // would read as FULL travel — an early drag would then invent a v_pos.
    if (!Number.isFinite(hF)) return null;
    const up = vPosTravelUp(hF);
    if (up <= VPOS_TRAVEL_EPS) return null;
    const d = Math.max(-up, Math.min(frac - 0.5, up));
    if (d === 0) return 0;
    return clampVPos(d / (d < 0 ? up : vPosTravelDown(hF, band)));
};

// Kept source region (fractions) under the 2:3 cover fill, mirroring _cover_resize;
// shared by crop overlay and slider bounds so they can't disagree.
export const coverKeep = (ratio, zoom) => {
    const target = 2 / 3;
    const z = Math.max(CONTROL_RANGES.zoom.min, Math.min(zoom || 1, CONTROL_RANGES.zoom.max));
    const wide = 1 / ratio > target;
    const rawW = wide ? (target * ratio) / z : 1 / z;
    const rawH = wide ? 1 / z : 1 / target / ratio / z;
    // A raw fraction over 1 = the art no longer fills the canvas: _cover_resize's
    // zoom-out branch, symmetric (_v_pos_top) and without an extend band.
    return {
        wF: Math.min(1, rawW),
        hF: Math.min(1, rawH),
        band: rawW <= 1 && rawH <= 1 ? COVER_EXTEND_BAND : 0,
    };
};

// Same for the asset frames (render_framed_art): fit scales the source INTO the
// frame, cover fills it, and neither can hide an extend band.
export const framedKeep = (ratio, zoom, aspect, fitMode) => {
    const z = Math.max(CONTROL_RANGES.zoom.min, Math.min(zoom || 1, CONTROL_RANGES.zoom.max));
    const base = fitMode === 'fit' ? Math.min(1, aspect / ratio) : Math.max(1, aspect / ratio);
    const s = base * z;
    return { wF: Math.min(1, 1 / s), hF: Math.min(1, aspect / (ratio * s)), band: 0 };
};

// Slider bounds for a kept region: a direction with no travel collapses to 0. `dead` =
// no travel at all, a disabled slider.
export const vPosBounds = (hF, band = 0) => {
    const min = vPosTravelUp(hF) > VPOS_TRAVEL_EPS ? CONTROL_RANGES.vPos.min : 0;
    const max = vPosTravelDown(hF, band) > VPOS_TRAVEL_EPS ? CONTROL_RANGES.vPos.max : 0;
    return { min, max, dead: min === 0 && max === 0 };
};
export const clampToBounds = (v, { min, max }) =>
    Math.max(min, Math.min(Number.isFinite(Number(v)) ? Number(v) : 0, max));
// Say which direction collapsed and why. `oneSided`: the poster's fit/extend renderers
// anchor from the TOP over 0..1, so negative has no meaning.
export const vPosTip = ({ min, dead }, { oneSided = false, frame = 'crop' } = {}) => {
    if (dead)
        return `No vertical travel at this zoom — the art no longer fills the ${frame}, so the renderer centres it. Raise Zoom to pan.`;
    if (oneSided) return `Positions the fitted photo from the top of the ${frame}.`;
    if (min === 0)
        return `Up needs source above the ${frame}: at this zoom the kept region already fills its height. Raise Zoom past 1x for negative travel.`;
    // No down-only case to handle: down travel is up + the band, so losing it
    // means losing both, which `dead` already caught.
    return 'Slides the framing at the same size. Positive continues past the photo’s bottom edge into the gradient.';
};

export const cl2kLogoBaseline = kind =>
    (kind || '').toLowerCase() === 'collection'
        ? CL2K_LOGO_BASELINE_COLLECTION
        : CL2K_LOGO_BASELINE_MAIN;

// Overlay box as percentages of the 2:3 preview, or null. boxW/boxH come from the
// backend (geo.auto_logo_size); maxWidth = fallback, ~15% over on wide logos.
export const logoBoxPct = ({
    natW,
    natH,
    boxW,
    boxH,
    maxWidth,
    scale = 1,
    yOffset = 0,
    baseline,
}) => {
    if (!natW || !natH) return null;
    const base = baseline || CL2K_LOGO_BASELINE_MAIN;
    const s = Math.max(
        CONTROL_RANGES.logoScale.min,
        Math.min(scale || 1, CONTROL_RANGES.logoScale.max)
    );
    const off = Math.max(
        CONTROL_RANGES.logoYOffset.min,
        Math.min(Math.round(yOffset || 0), CONTROL_RANGES.logoYOffset.max)
    );
    let targetW;
    let targetH;
    if (boxW > 0 && boxH > 0) {
        targetW = boxW;
        targetH = boxH;
    } else {
        targetW = Math.min(maxWidth || 700, CL2K_LOGO_WIDTH_MAX);
        targetH = Math.round((natH * targetW) / natW);
        const maxH = base - CL2K_LOGO_ZONE_TOP;
        if (targetH > maxH) {
            targetH = maxH;
            targetW = Math.round((natW * targetH) / natH);
        }
    }
    // Scale the box as a whole and keep it on the canvas, mirroring _place_logo; the
    // width guides are not a clamp.
    targetW = Math.round(targetW * s);
    targetH = Math.round(targetH * s);
    if (targetW > CL2K_CANVAS_W) {
        targetH = Math.round((targetH * CL2K_CANVAS_W) / targetW);
        targetW = CL2K_CANVAS_W;
    }
    if (targetH > CL2K_CANVAS_H) {
        targetW = Math.round((targetW * CL2K_CANVAS_H) / targetH);
        targetH = CL2K_CANVAS_H;
    }
    let top = base - targetH + off;
    top = Math.max(0, Math.min(top, CL2K_CANVAS_H - targetH));
    const left = CL2K_CANVAS_W / 2 - targetW / 2;
    return {
        left: (left / CL2K_CANVAS_W) * 100,
        top: (top / CL2K_CANVAS_H) * 100,
        width: (targetW / CL2K_CANVAS_W) * 100,
        height: (targetH / CL2K_CANVAS_H) * 100,
    };
};
