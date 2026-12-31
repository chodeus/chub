// Mirrors backend/util/cl2k/renderer.py: _place_logo (logo box) and _cover_resize (crop).
// Same maths the backend uses to size + bottom-align the clear logo, so a CSS
// overlay drawn with /logo-processed bytes lands exactly where a render would.
// All px are on the locked 1000×1500 CL2K canvas.
export const CL2K_CANVAS_W = 1000;
export const CL2K_CANVAS_H = 1500;
// Bottom baselines verified against the PSDs in refs/ (template + finished
// posters all bottom-align their LOGO layer at exactly these guides).
export const CL2K_LOGO_BASELINE_MAIN = 1352; // geo.MAIN_LOGO_BOTTOM ("Main Logo Bottom")
export const CL2K_LOGO_BASELINE_COLLECTION = 1319; // geo.COLLECTION_LOGO_BOTTOM
const CL2K_LOGO_WIDTH_MAX = 800; // geo.LOGO_WIDTH_MAX (guide line, not a clamp)
export const CL2K_LOGO_ZONE_TOP = 1100; // geo.LOGO_ZONE_TOP ("Main Logo Height")
export const CL2K_BORDER_WIDTH = 25; // geo.BORDER_WIDTH (PSD stroke, Style=Inside)
// Slider/clamp ranges — mirror of geometry.py's interactive control ranges (the
// backend pydantic Field/Form ge/le validate against the same numbers). Keep in
// sync with backend/util/cl2k/geometry.py.
export const CONTROL_RANGES = {
    logoScale: { min: 0.25, max: 3 }, // geo.LOGO_SCALE_MIN/MAX
    logoYOffset: { min: -600, max: 200 }, // geo.LOGO_Y_OFFSET_MIN/MAX
    zoom: { min: 0.5, max: 3 }, // geo.ZOOM_MIN/MAX
    vPos: { min: -1, max: 1 }, // geo.V_POS_MIN/MAX — 0 = centred
};

const clampVPos = v =>
    Math.max(CONTROL_RANGES.vPos.min, Math.min(Number(v) || 0, CONTROL_RANGES.vPos.max));

// v_pos (-1..1, 0 = centred) <-> the 0..1 source fraction the crop-box overlays
// draw with. `hF` is the kept box's height as a fraction of the scaled source, so
// travel is the real slack — (1 - hF) / 2 — not half the whole source.
// The two directions are NOT symmetric in cover mode: _cover_resize pans down
// through the source AND up to black_allow past its bottom edge, edge-extended
// into the gradient. `band` mirrors that; paths that crop through _v_pos_top
// (render_framed_art, and _cover_resize's own zoom-out branch) are symmetric and
// leave it 0. A 16:9 backdrop at zoom 1 is the case that makes this matter: it
// cover-fills to exactly the canvas, so hF is 1 and the ONLY travel it has is the
// band.
const COVER_EXTEND_BAND = 0.3; // renderer._cover_resize: black_allow = 0.30 * CANVAS_H
const vPosClampHF = hF => Math.min(1, Math.max(0, hF || 0));
const vPosTravelUp = hF => (1 - vPosClampHF(hF)) / 2;
const vPosTravelDown = (hF, band = 0) => vPosTravelUp(hF) + band * vPosClampHF(hF);
export const vPosToFrac = (vPos, hF, band = 0) => {
    const v = clampVPos(vPos);
    return 0.5 + v * (v < 0 ? vPosTravelUp(hF) : vPosTravelDown(hF, band));
};
// Inverse, for turning a drag on the crop box back into v_pos. A drag moves the
// BOX, so it may only address travel that is ON the image: clamped to the box's
// reachable centre range, which leaves the extend `band` to the slider. null =
// no source travel at all (a 16:9 backdrop at zoom 1 cover-fills exactly, so the
// band is its ONLY travel) — the caller must then keep the user's v_pos, NOT
// drive it from a horizontal drag.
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

// Kept region of the source (fractions) under the 2:3 cover fill — mirror of
// _cover_resize's scale + crop. Shared by the crop overlay and the slider bounds
// so they can't disagree about how much travel exists.
export const coverKeep = (ratio, zoom) => {
    const target = 2 / 3;
    const z = Math.max(CONTROL_RANGES.zoom.min, Math.min(zoom || 1, CONTROL_RANGES.zoom.max));
    const wide = 1 / ratio > target;
    const rawW = wide ? (target * ratio) / z : 1 / z;
    const rawH = wide ? 1 / z : 1 / target / ratio / z;
    // Either raw fraction over 1 means the art no longer fills the canvas —
    // _cover_resize's zoom-out branch, which crops through the symmetric
    // _v_pos_top and so has no extend band.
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

// Slider bounds for a kept region: a direction with no travel collapses to 0, so
// the control can't offer a range the renderer will ignore. `dead` = no travel at
// all, which is a disabled slider rather than a 0..0 one.
export const vPosBounds = (hF, band = 0) => {
    const min = vPosTravelUp(hF) > VPOS_TRAVEL_EPS ? CONTROL_RANGES.vPos.min : 0;
    const max = vPosTravelDown(hF, band) > VPOS_TRAVEL_EPS ? CONTROL_RANGES.vPos.max : 0;
    return { min, max, dead: min === 0 && max === 0 };
};
export const clampToBounds = (v, { min, max }) =>
    Math.max(min, Math.min(Number.isFinite(Number(v)) ? Number(v) : 0, max));
// A collapsed direction is state, not a broken control — say which and why.
// `oneSided`: the poster's fit/extend renderers anchor from the TOP over 0..1, so
// negative is meaningless there by design rather than for want of source.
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

// natW/natH = trimmed logo dims (from /logo-processed); boxW/boxH = the box the
// backend computed for them (geo.auto_logo_size — what _place_logo uses, so the
// overlay matches the render). maxWidth = flat-guide fallback, over-sizes wide
// logos ~15%. baseline = the kind's bottom guide (geo.logo_baseline mirror).
// Returns the overlay box as percentages of the 2:3 preview, or null.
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
    // Scale the guide-fit box as a whole; keep it on the canvas (aspect kept) —
    // mirrors _place_logo so the overlay still lands pixel-exact. The width
    // guides are guidelines only, not a clamp.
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
