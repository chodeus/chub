import React, { useState } from 'react';

import { Toggle } from '../../components/ui/index.js';
import {
    CL2K_CANVAS_W,
    CL2K_CANVAS_H,
    CL2K_LOGO_BASELINE_MAIN,
    CL2K_LOGO_BASELINE_COLLECTION,
    CL2K_LOGO_ZONE_TOP,
    CL2K_BORDER_WIDTH,
} from './cl2kGeometry.js';

// The template's own guides, drawn over a 2:3 poster preview as Photoshop-style
// cyan lines. Verified 2026-06-13 against the embedded guide resources of the
// PSDs in refs/ (template + finished creator posters — all carry the identical
// set: x 100/200/500/800/900, y 1100/1319/1352/1375; the 150/850 pair is the
// creator's own 700px addition). Positions are fractions of the 1000×1500
// canvas, so the overlay lines up with any rendered preview. Each line explains
// itself on hover (what the guide means) — that's the point of the overlay,
// since the lines alone are cryptic. Inline styles only — this must not depend
// on utility classes existing.
const CL2K_GUIDES = [
    { label: 'Max logo width', o: 'x', p: 100 },
    { label: 'Recommended logo width (700px box) — the creator’s usual width', o: 'x', p: 150 },
    { label: 'Main logo width (600px box)', o: 'x', p: 200 },
    { label: 'Main logo width (600px box)', o: 'x', p: 800 },
    { label: 'Recommended logo width (700px box) — the creator’s usual width', o: 'x', p: 850 },
    { label: 'Max logo width', o: 'x', p: 900 },
    {
        label: 'Main logo height — logos shouldn’t rise above this line',
        o: 'y',
        p: CL2K_LOGO_ZONE_TOP,
    },
    {
        label: 'Collection logo bottom — collection logos sit on this line',
        o: 'y',
        p: CL2K_LOGO_BASELINE_COLLECTION,
    },
    {
        label: 'Main logo bottom — movie/show logos sit on this line',
        o: 'y',
        p: CL2K_LOGO_BASELINE_MAIN,
    },
    { label: 'Gradient darkest line', o: 'y', p: 1375 },
];
const GUIDE_CYAN = 'rgba(0, 255, 255, 0.6)';
const GUIDE_CYAN_HOVER = 'rgba(0, 255, 255, 0.95)';

// One guide line + its hover label. A wide transparent strip is the hover target
// (a 1px line is near-impossible to hover); the visible line sits centred inside
// it. The label chip is anchored to grow toward the canvas centre so it never
// clips at the preview edge.
const GuideLine = ({ label, o, p }) => {
    const [hover, setHover] = useState(false);
    const vertical = o === 'x';
    const at = vertical ? `${p / 10}%` : `${p / 15}%`;
    const strip = vertical
        ? { top: 0, bottom: 0, left: at, width: 12, marginLeft: -6 }
        : { left: 0, right: 0, top: at, height: 12, marginTop: -6 };
    const line = vertical
        ? { top: 0, bottom: 0, left: 6, width: 1 }
        : { left: 0, right: 0, top: 6, height: 1 };
    const chip = vertical
        ? { top: 6, ...(p < 500 ? { left: 8 } : { right: 8 }) }
        : { left: 8, top: 6, transform: 'translateY(-50%)' };
    return (
        <div
            style={{ position: 'absolute', pointerEvents: 'auto', cursor: 'help', ...strip }}
            onMouseEnter={() => setHover(true)}
            onMouseLeave={() => setHover(false)}
        >
            <div
                style={{
                    position: 'absolute',
                    background: hover ? GUIDE_CYAN_HOVER : GUIDE_CYAN,
                    ...line,
                }}
            />
            {hover && (
                <span
                    style={{
                        position: 'absolute',
                        whiteSpace: 'nowrap',
                        fontSize: 10,
                        lineHeight: 1.3,
                        padding: '2px 6px',
                        borderRadius: 4,
                        color: '#04121a',
                        background: 'rgba(0, 255, 255, 0.92)',
                        boxShadow: '0 2px 6px rgba(0, 0, 0, 0.4)',
                        pointerEvents: 'none',
                        zIndex: 2,
                        ...chip,
                    }}
                >
                    {label}
                </span>
            )}
        </div>
    );
};

export const GuideOverlay = () => (
    <div style={{ position: 'absolute', inset: 0, pointerEvents: 'none' }}>
        {CL2K_GUIDES.map((g, i) => (
            <GuideLine key={`${g.o}${g.p}-${i}`} {...g} />
        ))}
    </div>
);

// The template's BORDER LAYER is the TOPMOST layer, so the frame paints OVER the
// logo. The preview stacks the other way round — the server render underneath
// already carries the frame, then the live logo is drawn on top of it — so a logo
// the slider pushes past x=975 looked like it cleared the border here and then
// came back clipped once saved. Repainting the frame above the logo restores the
// template's order; white over white is idempotent, so the frame already baked
// into the preview image is unaffected.
export const FrameOverlay = () => (
    <div style={{ position: 'absolute', inset: 0, pointerEvents: 'none' }}>
        {/* Four filled edges rather than a CSS border: border-width takes a
            <length> only, never a percentage, so a percentage border is dropped
            outright and the overlay renders nothing. width/height/inset DO take
            percentages, which is what keeps the frame proportional to whatever
            size the preview is displayed at. */}
        {[
            { top: 0, left: 0, right: 0, height: `${(CL2K_BORDER_WIDTH / CL2K_CANVAS_H) * 100}%` },
            {
                bottom: 0,
                left: 0,
                right: 0,
                height: `${(CL2K_BORDER_WIDTH / CL2K_CANVAS_H) * 100}%`,
            },
            { top: 0, bottom: 0, left: 0, width: `${(CL2K_BORDER_WIDTH / CL2K_CANVAS_W) * 100}%` },
            { top: 0, bottom: 0, right: 0, width: `${(CL2K_BORDER_WIDTH / CL2K_CANVAS_W) * 100}%` },
        ].map((edge, i) => (
            <div key={i} style={{ position: 'absolute', background: '#fff', ...edge }} />
        ))}
    </div>
);

// CL2K-guides toggle pill (the row beside it supplies the "CL2K guides" label).
export const GuidesToggle = ({ show, onChange }) => (
    <Toggle checked={show} onChange={onChange} label="Toggle CL2K guides" />
);
