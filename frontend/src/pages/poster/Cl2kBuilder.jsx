import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useSearchParams } from 'react-router';

import { cl2kMakerAPI } from '../../utils/api/cl2k_maker.js';
import { Button } from '../../components/ui/index.js';
import { CONTROL_RANGES, coverKeep, vPosBounds, clampToBounds } from './cl2kGeometry.js';
import { SS_BUILDER, ssRead, ssWrite } from './cl2kDraft.js';
import {
    BAND_LABEL_OPTIONS,
    aiUnavailableReason,
    lamaDetectReady,
    customSig,
    useMountedRef,
    pollSeasonsBatch,
    seasonsBatchToast,
    slugify,
    parseSeasonList,
    downloadBlob,
    savedToast,
} from './cl2kHelpers.js';
import { useSaveTargets } from './Cl2kPanelParts.jsx';
import { IdEditor } from './Cl2kTitlePicker.jsx';
import { RenderPanel } from './Cl2kRenderPanel.jsx';
import { SquareArtPanel, BackgroundArtPanel } from './Cl2kArtPanels.jsx';
import { LogoAssetPanel } from './Cl2kLogoAssetPanel.jsx';

// Top-level tabs = WHAT you're building. Sources (TMDB/fanart/Plex/Upload) are
// chosen per-picker inside each page (see SourceSelector).
const BUILD_TABS = [
    { key: 'poster', label: 'Poster', icon: 'image', ar: '2:3' },
    { key: 'background', label: 'Background', icon: 'wallpaper', ar: '16:9' },
    { key: 'square', label: 'Square art', icon: 'crop_square', ar: '1:1' },
    { key: 'logo', label: 'Logo', icon: 'sell', ar: 'logo' },
];
// Retired tab keys (source-as-tab, the Finished-poster tab, and the removed
// Edit-poster / upload-backdrop tabs) → the unified 'poster' build tab, so a
// saved session migrates instead of landing on a tab that no longer exists.
// Editing a finished poster — G-Drive pick or manual upload — all lives in the
// Poster tab now, so there's no separate Edit-poster tab.
const TAB_MIGRATE = {
    tmdb: 'poster',
    fanart: 'poster',
    plex: 'poster',
    'upload-poster': 'poster',
    'upload-backdrop': 'poster',
    edit: 'poster',
};

export const Builder = ({ item, config, uploadStatus, onReset, onItemChange, toast }) => {
    // Restore the builder's selections from the session snapshot (written by the
    // effect below, cleared when a new title is picked) so they survive
    // navigation. Read once on mount.
    const saved = useMemo(() => ssRead(SS_BUILDER, {}), []);
    const [searchParams] = useSearchParams();

    // Migrate retired tab keys to the unified 'poster' build tab (see TAB_MIGRATE)
    // so a saved session never lands on a tab that no longer exists. A deep link
    // from Unmatched → Additional artwork carries ?asset=<tab> so the maker opens
    // on the right asset tab (background / square / logo) ready to build it.
    const [tab, setTab] = useState(() => {
        const assetParam = searchParams.get('asset');
        if (assetParam && BUILD_TABS.some(t => t.key === assetParam)) return assetParam;
        const t = saved.tab ?? 'poster';
        return TAB_MIGRATE[t] || t;
    });
    const [editIds, setEditIds] = useState(false);

    // Save destinations (output dir / Drive) — shared by every save flow below.
    const saveTargets = useSaveTargets(uploadStatus);

    // Art (shared across the TMDB / fanart / Plex tabs)
    const [tmdbArt, setTmdbArt] = useState(null);
    const [fanartArt, setFanartArt] = useState(null);
    const [plexArt, setPlexArt] = useState(null);
    // TMDB season-level posters (portrait 2:3) — only for season posters.
    const [seasonArt, setSeasonArt] = useState(null);
    const [loadingArt, setLoadingArt] = useState(true);
    const [backdrop, setBackdrop] = useState(saved.backdrop ?? null); // file_path | absolute url
    const [logo, setLogo] = useState(saved.logo ?? null);
    // Per-picker sources on the Poster page (persisted so a restored fanart/plex
    // selection comes back with its own grid showing, not an unhighlighted TMDB).
    const [backdropSource, setBackdropSource] = useState(saved.backdropSource ?? 'tmdb');
    const [logoSource, setLogoSource] = useState(saved.logoSource ?? 'tmdb');
    // Custom uploaded logo (one-off, not persisted): { b64, name, url }. When set
    // it overrides the chosen TMDB/fanart `logo` path.
    const [customLogo, setCustomLogo] = useState(null);
    const setCustomLogoExclusive = useCallback(c => {
        setCustomLogo(c);
        if (c) setLogo(null); // custom logo replaces a chosen TMDB/fanart logo
    }, []);
    // Custom uploaded backdrop (the 'Upload' backdrop source): { b64, name, url }.
    // Mutually exclusive with a picker-chosen `backdrop` path.
    const [customBackdrop, setCustomBackdrop] = useState(null);

    // Crop framing. "cover" scales up + crops to fill (focal point below); "fit"
    // scales the backdrop down to the canvas width and black-pads the bottom so
    // subjects spread across a wide backdrop all stay in frame (the artist
    // technique). `crop` (0..1 {x,y,w,h}) isolates the subject region for fit mode.
    const [fitMode, setFitMode] = useState(saved.fitMode ?? 'cover');
    const [crop, setCrop] = useState(saved.crop ?? null);
    // Vertical position (-1..1, 0 = centred) — the ONE vertical control. In
    // fit/extend it positions the fitted photo; in Fill it pans the framing at the
    // same size (down flows real artwork into the gradient, up is source-bounded).
    const [vPos, setVPos] = useState(saved.vPos ?? 0);
    // Zoom (>=1) for fit/extend: enlarge the subject above the full-width fit so a
    // wide backdrop isn't shrunk to a tiny strip.
    const [zoom, setZoom] = useState(saved.zoom ?? 1);
    const [focusX, setFocusX] = useState(saved.focusX ?? 0.5);
    // Mirror flips the ARTWORK only, at the end of the backend's framing — the
    // crop box, focal point and AI mask all stay in unmirrored source space, so
    // nothing here re-maps and the framer keeps showing the source as it is.
    const [mirror, setMirror] = useState(saved.mirror ?? false);
    // Measured by CropFramer's <img onLoad>; owned here because the Vertical
    // position slider's real range depends on it. null until measured.
    const [backdropRatio, setBackdropRatio] = useState(null);

    // How much travel v_pos really has at this ratio/zoom. Fill is the only
    // two-sided mode; fit/extend anchor from the top over 0..1.
    const vPosBoundsFor = useCallback((mode, ratio, z) => {
        if (mode !== 'cover') return { min: 0, max: 1, dead: false };
        if (!ratio) return { min: CONTROL_RANGES.vPos.min, max: 1, dead: false };
        const { hF, band } = coverKeep(ratio, z);
        return vPosBounds(hF, band);
    }, []);
    const vPosLimits = useMemo(
        () => vPosBoundsFor(fitMode, backdropRatio, zoom),
        [vPosBoundsFor, fitMode, backdropRatio, zoom]
    );
    // Raising a range input's `min` above its current `value` moves the thumb
    // WITHOUT firing onChange, so the shown position would lie about the state.
    // Every setter that can shrink the range re-clamps v_pos itself.
    const setZoomClamped = useCallback(
        z => {
            setZoom(z);
            setVPos(v => clampToBounds(v, vPosBoundsFor(fitMode, backdropRatio, z)));
        },
        [vPosBoundsFor, fitMode, backdropRatio]
    );
    const onBackdropRatio = useCallback(
        r => {
            setBackdropRatio(r);
            setVPos(v => clampToBounds(v, vPosBoundsFor(fitMode, r, zoom)));
        },
        [vPosBoundsFor, fitMode, zoom]
    );

    // Framing is tuned for ONE image: a crop box, zoom, focal point and vertical
    // pan chosen for backdrop A are meaningless on backdrop B, and silently
    // carrying them over produced posters framed by the previous picture. Picking
    // a new TITLE already resets everything (Builder remounts on selectionKey),
    // so this covers switching the backdrop WITHIN a title. Done in the setters
    // rather than an effect — the repo's react-hooks/set-state-in-effect rule
    // forbids resetting state from a useEffect.
    const resetFraming = useCallback(() => {
        setCrop(null);
        setVPos(0);
        setZoom(1);
        setFocusX(0.5);
        setMirror(false); // which way a subject faces is a property of THAT image
        setBackdropRatio(null); // re-measured by the new image's onLoad
    }, []);
    // fitMode is deliberately NOT reset — it's a per-user way of working
    // (Fill vs Fit), not a property of the chosen image.
    // v_pos is only two-sided in Fill: the fit/extend renderers anchor the photo
    // from the TOP over 0..1, so negative has no meaning there. Clamp on the way
    // in rather than let the backend silently floor it.
    const setFitModeClamped = useCallback(
        mode => {
            setFitMode(mode);
            setVPos(v => clampToBounds(v, vPosBoundsFor(mode, backdropRatio, zoom)));
        },
        [vPosBoundsFor, backdropRatio, zoom]
    );
    const setBackdropExclusive = useCallback(
        p => {
            setBackdrop(p);
            if (p) setCustomBackdrop(null);
            resetFraming();
        },
        [resetFraming]
    );
    const setCustomBackdropExclusive = useCallback(
        c => {
            setCustomBackdrop(c);
            if (c) setBackdrop(null);
            resetFraming();
        },
        [resetFraming]
    );

    // Logo size override (1 = the strict CL2K guide box; >1 enlarges the whole
    // guide-fit box past the width guides, capped only by the canvas).
    const [logoScale, setLogoScale] = useState(saved.logoScale ?? 1);
    // Logo vertical offset (px from the locked baseline; positive = down).
    const [logoYOffset, setLogoYOffset] = useState(saved.logoYOffset ?? 0);
    // Per-render whiten override; null = the module config (whiten_logo).
    const [whitenLogo, setWhitenLogo] = useState(saved.whitenLogo ?? null);
    const effectiveWhiten = whitenLogo === null ? (config?.whiten_logo ?? true) : whitenLogo;
    // Flat white: paint the logo a pure-white silhouette (no two-tone keylines) —
    // for already-stylised/outline logos the CL2K-white pass mangles. Wins over whiten.
    const [flatWhite, setFlatWhite] = useState(saved.flatWhite ?? false);
    // 3D logo: keep extruded art's lit face, drop the extrusion. Wins over flat.
    const [logo3d, setLogo3d] = useState(saved.logo3d ?? false);
    // Invert logo: white -> transparent, black -> white (plate/sticker art).
    const [invertLogo, setInvertLogo] = useState(saved.invertLogo ?? false);

    // Season variant (shows only)
    const [seasonNumber, setSeasonNumber] = useState(saved.seasonNumber ?? '');
    const [bulkSeasons, setBulkSeasons] = useState(saved.bulkSeasons ?? '');
    // Optional bottom banner (e.g. COMPLETE LIMITED SERIES). Overrides the auto
    // COLLECTION / season label — including on a season poster, so a limited
    // series can show COMPLETE LIMITED SERIES in place of SEASON N (the file is
    // still saved as `- Season NN`). Drop a stale saved value no longer in the
    // options (e.g. the retired "SPECIALS", now made via Season 0) so it can't
    // silently re-apply.
    const [bandLabel, setBandLabel] = useState(() =>
        BAND_LABEL_OPTIONS.some(o => o.value === saved.bandLabel) ? saved.bandLabel : ''
    );

    // AI text-removal
    const [removeText, setRemoveText] = useState(saved.removeText ?? false);
    const [maskB64, setMaskB64] = useState(null);
    const [brushSize, setBrushSize] = useState(18);

    // Persist the builder selections (not the ephemeral mask/preview) so the
    // in-progress poster is restored on return.
    useEffect(() => {
        ssWrite(SS_BUILDER, {
            tab,
            backdrop,
            logo,
            backdropSource,
            logoSource,
            fitMode,
            crop,
            vPos,
            zoom,
            focusX,
            mirror,
            logoScale,
            logoYOffset,
            whitenLogo,
            flatWhite,
            logo3d,
            invertLogo,
            seasonNumber,
            bulkSeasons,
            bandLabel,
            removeText,
        });
    }, [
        tab,
        backdrop,
        logo,
        backdropSource,
        logoSource,
        fitMode,
        crop,
        vPos,
        zoom,
        focusX,
        mirror,
        logoScale,
        logoYOffset,
        whitenLogo,
        flatWhite,
        logo3d,
        invertLogo,
        seasonNumber,
        bulkSeasons,
        bandLabel,
        removeText,
    ]);

    // Preview
    const [previewUrl, setPreviewUrl] = useState(null);
    const [previewing, setPreviewing] = useState(false);
    const [busy, setBusy] = useState(false);
    // Live "n/total" readout while a background season batch runs (see runBulkSeasons).
    const [bulkProgress, setBulkProgress] = useState('');
    // Cleared on unmount so the season poll loop below stops (no setState leak).
    const bulkMountedRef = useMountedRef();

    // A real (chosen/custom) logo is drawn as a live overlay on the logo-less base
    // so the size/position sliders move it without a server render. No logo = a
    // text wordmark, which is baked into the base instead (can't overlay it).
    //
    // Two processed variants: `processedBase` (no touch-up) is the STABLE image
    // the B/W touch-up brush draws over — it must not change as strokes land, or
    // the accumulated mask would be lost; `processedLogo` (touch-up applied) is
    // what the live overlay shows and the render bakes in.
    const hasLogo = !!(logo || customLogo);
    // Strokes are keyed to the (logo, whiten, invert) they were drawn over: a
    // stale key makes the mask a derived no-op instead of needing a reset-in-effect.
    const flipKey = `${customSig(customLogo) || logo}|${effectiveWhiten}|${flatWhite}|${logo3d}|${invertLogo}`;
    const [logoFlip, setLogoFlip] = useState(null); // { key, b64 }
    const logoFlipB64 = logoFlip && logoFlip.key === flipKey ? logoFlip.b64 : null;
    const setLogoFlipB64 = useCallback(
        b64 => setLogoFlip(b64 ? { key: flipKey, b64 } : null),
        [flipKey]
    );
    // Eraser strokes are keyed to the LOGO only (erasing is geometric — it survives
    // colour-mode switches, unlike the colour-dependent B/W flip).
    const eraseKey = customSig(customLogo) || logo;
    const [logoErase, setLogoErase] = useState(null); // { key, b64 }
    const logoEraseB64 = logoErase && logoErase.key === eraseKey ? logoErase.b64 : null;
    const setLogoEraseB64 = useCallback(
        b64 => setLogoErase(b64 ? { key: eraseKey, b64 } : null),
        [eraseKey]
    );
    const [processedBase, setProcessedBase] = useState(null);
    const [processedEdited, setProcessedEdited] = useState(null); // { forKey, data } — flip+erase
    const logoReq = useCallback(
        extra =>
            cl2kMakerAPI
                .logoProcessed({
                    ...(customLogo?.b64 ? { logo_b64: customLogo.b64 } : { logo_path: logo }),
                    whiten: effectiveWhiten,
                    flat_white: flatWhite,
                    logo_3d: logo3d,
                    invert: invertLogo,
                    kind: item.kind,
                    ...extra,
                })
                .then(resp => {
                    const d = resp?.data;
                    return d?.b64
                        ? {
                              dataUrl: `data:image/png;base64,${d.b64}`,
                              width: d.width,
                              height: d.height,
                              boxW: d.box_w,
                              boxH: d.box_h,
                              maxWidth: d.max_width,
                          }
                        : null;
                }),
        [customLogo, logo, effectiveWhiten, flatWhite, logo3d, invertLogo, item.kind]
    );
    useEffect(() => {
        if (!hasLogo) return undefined; // no fetch; `overlayLogo` below hides it
        let cancelled = false;
        logoReq({})
            .then(d => {
                if (!cancelled) setProcessedBase(d);
            })
            .catch(() => {
                if (!cancelled) setProcessedBase(null);
            });
        return () => {
            cancelled = true;
        };
    }, [hasLogo, logoReq]);
    const editKey = `${flipKey}|${logoFlipB64 || ''}|${logoEraseB64 || ''}`;
    const hasEdit = !!(logoFlipB64 || logoEraseB64);
    useEffect(() => {
        if (!hasEdit) return undefined; // overlay derives to the base below
        let cancelled = false;
        logoReq({ flip_b64: logoFlipB64, erase_b64: logoEraseB64 })
            .then(d => {
                if (!cancelled) setProcessedEdited({ forKey: editKey, data: d });
            })
            .catch(() => {
                if (!cancelled) setProcessedEdited(null);
            });
        return () => {
            cancelled = true;
        };
    }, [editKey, hasEdit, logoFlipB64, logoEraseB64, logoReq]);
    // Only show the overlay while a logo is selected (the fetched bytes may lag a
    // deselect by a tick). Derived, so no reset-setState in the effects above; the
    // edited variant is used only while it matches the current masks.
    const processedLogo =
        hasEdit && processedEdited?.forKey === editKey ? processedEdited.data : processedBase;
    const overlayLogo = hasLogo ? processedLogo : null;

    const isSeasonPoster = item.kind === 'show' && String(seasonNumber).trim() !== '';
    const effectiveKind = isSeasonPoster ? 'season' : item.kind;

    // Picking a banner (e.g. COMPLETE LIMITED SERIES) on a show with no season
    // number defaults it to Season 1: that banner belongs on the limited series'
    // season poster, so this saves it to the season slot rather than the main
    // show poster. An explicit season number is never overridden, and clearing
    // the season afterwards keeps the banner — a main-poster banner stays
    // possible.
    const onBandLabel = useCallback(
        value => {
            setBandLabel(value);
            if (value && item.kind === 'show' && String(seasonNumber).trim() === '') {
                setSeasonNumber('1');
            }
        },
        [item.kind, seasonNumber]
    );

    // Load TMDB + fanart art. Builder is keyed by item, so selection/art state
    // starts fresh on each item — no synchronous resets needed here.
    useEffect(() => {
        let cancelled = false;
        (async () => {
            try {
                const [tm, fa, px] = await Promise.allSettled([
                    cl2kMakerAPI.images(item.tmdb_id, item.kind, {
                        tvdbId: item.tvdb_id,
                        imdbId: item.imdb_id,
                    }),
                    cl2kMakerAPI.fanartImages({
                        tmdbId: item.tmdb_id,
                        type: item.kind,
                        tvdbId: item.tvdb_id,
                        imdbId: item.imdb_id,
                    }),
                    // Read-only: resolves via the synced plex cache, returns empty
                    // (with a reason) when Plex isn't configured or the item isn't
                    // in a library. Fetched eagerly so it's also in the merged
                    // asset-tab lists, not just the Plex source tab.
                    cl2kMakerAPI.plexImages({
                        tmdbId: item.tmdb_id,
                        type: item.kind,
                        tvdbId: item.tvdb_id,
                        imdbId: item.imdb_id,
                    }),
                ]);
                if (cancelled) return;
                if (tm.status === 'fulfilled') setTmdbArt(tm.value?.data || null);
                if (fa.status === 'fulfilled') setFanartArt(fa.value?.data || null);
                if (px.status === 'fulfilled') setPlexArt(px.value?.data || null);
            } finally {
                if (!cancelled) setLoadingArt(false);
            }
        })();
        return () => {
            cancelled = true;
        };
        // Only the identity fields drive the fetch — editing other item fields
        // must not re-storm the art APIs (plexImages is uncached).
    }, [item.tmdb_id, item.tvdb_id, item.imdb_id, item.kind]);

    // Season posters: TMDB has portrait 2:3 season-level key-art, a better source
    // than fitting a show backdrop. Fetch it when building a season poster.
    useEffect(() => {
        if (!isSeasonPoster || !item.tmdb_id) return undefined;
        let cancelled = false;
        (async () => {
            try {
                const resp = await cl2kMakerAPI.seasonImages(item.tmdb_id, Number(seasonNumber), {
                    tvdbId: item.tvdb_id,
                    imdbId: item.imdb_id,
                });
                if (!cancelled) setSeasonArt(resp?.data || null);
            } catch {
                if (!cancelled) setSeasonArt(null);
            }
        })();
        return () => {
            cancelled = true;
        };
    }, [item.tmdb_id, item.tvdb_id, item.imdb_id, isSeasonPoster, seasonNumber]);

    // Revoke the preview object URL when it changes / unmounts.
    useEffect(() => {
        return () => {
            if (previewUrl) URL.revokeObjectURL(previewUrl);
        };
    }, [previewUrl]);

    const baseRequest = useMemo(
        () => ({
            kind: effectiveKind,
            title: item.title,
            tmdb_id: item.tmdb_id,
            year: item.year,
            tvdb_id: item.tvdb_id,
            imdb_id: item.imdb_id,
            season_number: isSeasonPoster ? Number(seasonNumber) : null,
            backdrop_path: customBackdrop ? null : backdrop,
            backdrop_b64: customBackdrop?.b64 || null,
            logo_path: logo,
            logo_b64: customLogo?.b64 || null,
            logo_scale: logoScale,
            logo_y_offset: logoYOffset,
            whiten: whitenLogo,
            flat_white: flatWhite,
            logo_3d: logo3d,
            invert: invertLogo,
            logo_flip_b64: logoFlipB64,
            logo_erase_b64: logoEraseB64,
            // AI text-removal is an explicit step now — the "Send to AI" button
            // erases the masked text and bakes the cleaned art into the backdrop.
            // Render/generate must NEVER run AI themselves, or a checked box with
            // no mask triggers a destructive maskless whole-poster regeneration.
            remove_text: false,
            mask_b64: null,
            fit_mode: fitMode,
            focus_x: focusX,
            crop_x: (fitMode === 'fit' || fitMode === 'extend') && crop ? crop.x : null,
            crop_y: (fitMode === 'fit' || fitMode === 'extend') && crop ? crop.y : null,
            crop_w: (fitMode === 'fit' || fitMode === 'extend') && crop ? crop.w : null,
            crop_h: (fitMode === 'fit' || fitMode === 'extend') && crop ? crop.h : null,
            // v_pos applies to every mode now (Fill pans up; fit/extend position).
            v_pos: vPos,
            zoom: zoom,
            mirror,
            // Banner overrides the auto COLLECTION / SEASON label — e.g. a season
            // poster drawing COMPLETE LIMITED SERIES in place of SEASON N.
            band_label: bandLabel,
            // Save destinations (ignored by /preview, honoured by /generate).
            save_local: saveTargets.saveLocal,
            upload_gdrive: saveTargets.uploadGdrive,
        }),
        [
            effectiveKind,
            item,
            isSeasonPoster,
            seasonNumber,
            backdrop,
            customBackdrop,
            logo,
            customLogo,
            logoScale,
            logoYOffset,
            whitenLogo,
            flatWhite,
            logo3d,
            invertLogo,
            logoFlipB64,
            logoEraseB64,
            fitMode,
            crop,
            vPos,
            zoom,
            focusX,
            mirror,
            bandLabel,
            saveTargets.saveLocal,
            saveTargets.uploadGdrive,
        ]
    );

    const setPreview = useCallback(blob => {
        const url = URL.createObjectURL(blob);
        setPreviewUrl(prev => {
            if (prev) URL.revokeObjectURL(prev);
            return url;
        });
    }, []);

    // Read the latest request inside the debounced effect without making its
    // identity a trigger (the effect fires off baseSig, below). The debounce
    // means the ref is always current by the time the timeout reads it.
    const baseRequestRef = useRef(baseRequest);
    useEffect(() => {
        baseRequestRef.current = baseRequest;
    }, [baseRequest]);

    // Signature of the fields that change the logo-less base. Logo size/position
    // (and title) are excluded when a real logo is chosen — the overlay handles
    // those live — and included only for the baked text-wordmark fallback.
    const baseSig = useMemo(
        () =>
            JSON.stringify({
                tab,
                k: effectiveKind,
                id: item.tmdb_id,
                sn: isSeasonPoster ? seasonNumber : null,
                bd: backdrop,
                cbd: customSig(customBackdrop),
                fm: fitMode,
                c: (fitMode === 'fit' || fitMode === 'extend') && crop ? crop : null,
                vp: vPos,
                zm: zoom,
                fx: focusX,
                mi: mirror,
                bl: bandLabel,
                pl: !hasLogo,
                ti: hasLogo ? null : item.title,
                ls: hasLogo ? null : logoScale,
                ly: hasLogo ? null : logoYOffset,
            }),
        [
            tab,
            effectiveKind,
            item.tmdb_id,
            item.title,
            isSeasonPoster,
            seasonNumber,
            backdrop,
            customBackdrop,
            fitMode,
            crop,
            vPos,
            zoom,
            focusX,
            mirror,
            bandLabel,
            hasLogo,
            logoScale,
            logoYOffset,
        ]
    );

    // Auto-render the cheap logo-less base shortly after a base-affecting change
    // settles — no more manual "Render preview" click for framing/backdrop/label.
    // AI text-removal is skipped here (slow); the Refresh button runs the full
    // render with AI when the user wants to see it.
    useEffect(() => {
        if (tab !== 'poster') return undefined;
        // No art chosen yet (picker path or custom upload) — nothing to render.
        if (!backdrop && !customBackdrop) return undefined;
        let cancelled = false;
        const aborter = new AbortController();
        const handle = setTimeout(async () => {
            setPreviewing(true);
            try {
                const blob = await cl2kMakerAPI.preview(
                    {
                        ...baseRequestRef.current,
                        place_logo: !hasLogo,
                        remove_text: false,
                        mask_b64: null,
                    },
                    { signal: aborter.signal }
                );
                if (!cancelled) setPreview(blob);
            } catch {
                /* auto-render stays quiet; the Refresh button surfaces errors */
            } finally {
                if (!cancelled) setPreviewing(false);
            }
        }, 300);
        return () => {
            cancelled = true;
            aborter.abort();
            clearTimeout(handle);
        };
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [baseSig]);

    // Manual full refresh from current inputs (no AI). Bake the logo only for the
    // text-wordmark fallback — a chosen logo stays a live overlay for the sliders.
    // Abort + sequence guard, matching the auto-render effect above: a second click
    // supersedes the first, so a slow stale render can't overwrite a newer preview
    // (or clear the spinner the newer one owns).
    const previewSeq = useRef(0);
    const previewAbort = useRef(null);
    // Bump the sequence BEFORE aborting: the aborted call still reaches its
    // `finally`, which must then see a newer seq and skip its setState.
    useEffect(
        () => () => {
            previewSeq.current += 1;
            previewAbort.current?.abort();
        },
        []
    );
    const runPreview = useCallback(async () => {
        previewAbort.current?.abort();
        const aborter = new AbortController();
        previewAbort.current = aborter;
        const seq = ++previewSeq.current;
        setPreviewing(true);
        try {
            const blob = await cl2kMakerAPI.preview(
                { ...baseRequest, place_logo: !hasLogo },
                { signal: aborter.signal }
            );
            if (seq === previewSeq.current) setPreview(blob);
        } catch (err) {
            if (!aborter.signal.aborted) toast.error(err.message || 'Preview failed');
        } finally {
            if (seq === previewSeq.current) setPreviewing(false);
        }
    }, [baseRequest, hasLogo, setPreview, toast]);

    const runGenerate = useCallback(async () => {
        setBusy(true);
        try {
            // Building a poster here is a deliberate, one-off action, so always
            // overwrite — "already generated" (a stale provenance row, even after
            // the file was deleted) shouldn't block a manual Generate. The skip is
            // only meant for the unattended scheduled batch run.
            const resp = await cl2kMakerAPI.generate({ ...baseRequest, force: true });
            savedToast(toast, resp?.data, 'Generated');
        } catch (err) {
            toast.error(err.message || 'Generate failed');
        } finally {
            setBusy(false);
        }
    }, [baseRequest, toast]);

    const runPsdExport = useCallback(async () => {
        setBusy(true);
        try {
            const blob = await cl2kMakerAPI.psdExport(baseRequest);
            downloadBlob(blob, `${slugify(item.title) || item.tmdb_id}.psd`);
        } catch (err) {
            toast.error(err.message || 'PSD export failed');
        } finally {
            setBusy(false);
        }
    }, [baseRequest, item, toast]);

    const runBulkSeasons = useCallback(async () => {
        const nums = parseSeasonList(bulkSeasons);
        if (!nums.length) {
            toast.error('Enter season numbers, e.g. 1,2,3');
            return;
        }
        if (!backdrop && !customBackdrop) {
            toast.error('Pick a backdrop first — seasons reuse the poster you built.');
            return;
        }
        setBusy(true);
        setBulkProgress(`0/${nums.length}`);
        try {
            // The seasons reuse the SAME backdrop + logo the user built in the
            // preview (mirrors baseRequest) instead of a server-side auto-pick.
            const resp = await cl2kMakerAPI.generateSeasons({
                tmdb_id: item.tmdb_id,
                title: item.title,
                seasons: nums,
                year: item.year,
                tvdb_id: item.tvdb_id,
                imdb_id: item.imdb_id,
                backdrop_path: customBackdrop ? null : backdrop,
                backdrop_b64: customBackdrop?.b64 || null,
                logo_path: logo,
                logo_b64: customLogo?.b64 || null,
                whiten: whitenLogo,
                flat_white: flatWhite,
                logo_3d: logo3d,
                invert: invertLogo,
                // Every season reuses the SAME logo, so it must carry the same
                // touch-up/erase edits the preview was built with.
                logo_flip_b64: logoFlipB64,
                logo_erase_b64: logoEraseB64,
                fit_mode: fitMode,
                focus_x: focusX,
                crop_x: (fitMode === 'fit' || fitMode === 'extend') && crop ? crop.x : null,
                crop_y: (fitMode === 'fit' || fitMode === 'extend') && crop ? crop.y : null,
                crop_w: (fitMode === 'fit' || fitMode === 'extend') && crop ? crop.w : null,
                crop_h: (fitMode === 'fit' || fitMode === 'extend') && crop ? crop.h : null,
                v_pos: vPos,
                zoom: zoom,
                mirror,
                logo_scale: logoScale,
                logo_y_offset: logoYOffset,
                save_local: saveTargets.saveLocal,
                upload_gdrive: saveTargets.uploadGdrive,
                // Deliberate manual action — overwrite existing season posters too.
                force: true,
            });
            const jobId = resp?.data?.job_id;
            if (!jobId) throw new Error(resp?.message || 'Could not start season batch');

            const d = await pollSeasonsBatch(jobId, bulkMountedRef, setBulkProgress);
            if (d) seasonsBatchToast(toast, d); // null = unmounted, outcome unknown
        } catch (err) {
            if (bulkMountedRef.current) toast.error(err.message || 'Season generation failed');
        } finally {
            if (bulkMountedRef.current) {
                setBusy(false);
                setBulkProgress('');
            }
        }
    }, [
        bulkMountedRef,
        bulkSeasons,
        item,
        backdrop,
        customBackdrop,
        logo,
        customLogo,
        whitenLogo,
        flatWhite,
        logo3d,
        invertLogo,
        logoFlipB64,
        logoEraseB64,
        saveTargets,
        fitMode,
        focusX,
        crop,
        vPos,
        zoom,
        mirror,
        logoScale,
        logoYOffset,
        toast,
    ]);

    // Per-source art map for the per-picker SourceSelector (Poster page picks
    // backdrop + logo sources independently from this).
    const artBySource = useMemo(
        () => ({ tmdb: tmdbArt, fanart: fanartArt, plex: plexArt }),
        [tmdbArt, fanartArt, plexArt]
    );
    const isRenderTab = tab === 'poster';

    return (
        <>
            {/* Selected title bar */}
            <section className="mt-6 px-4 py-3 bg-surface border border-border rounded-lg">
                <div className="flex items-center justify-between gap-3">
                    <div className="flex items-baseline gap-2.5 flex-wrap min-w-0">
                        <span className="font-display text-lg font-semibold text-fg truncate">
                            {item.title || `TMDB #${item.tmdb_id}`}
                        </span>
                        {item.year ? (
                            <span className="font-mono text-sm text-fg-subtle">{item.year}</span>
                        ) : null}
                        <span className="font-mono text-micro uppercase px-1.5 py-0.5 rounded bg-success/15 text-success">
                            {item.kind}
                        </span>
                        {item.tmdb_id ? (
                            <span className="font-mono text-meta px-2 py-0.5 rounded bg-surface-inset text-accent">
                                TMDB {item.tmdb_id}
                            </span>
                        ) : null}
                        {item.tvdb_id ? (
                            <span className="font-mono text-meta px-2 py-0.5 rounded bg-surface-inset text-accent">
                                TVDB {item.tvdb_id}
                            </span>
                        ) : null}
                        {item.imdb_id ? (
                            <span className="font-mono text-meta px-2 py-0.5 rounded bg-surface-inset text-accent">
                                {item.imdb_id}
                            </span>
                        ) : null}
                    </div>
                    <div className="flex items-center gap-2 shrink-0">
                        <Button
                            onClick={() => setEditIds(v => !v)}
                            variant="secondary"
                            icon="tag"
                            size="small"
                        >
                            Edit IDs
                        </Button>
                        <Button onClick={onReset} variant="secondary" icon="arrow_back">
                            Change title
                        </Button>
                    </div>
                </div>
                {editIds && <IdEditor item={item} onItemChange={onItemChange} />}
            </section>

            {/* Stage 2: build-type tabs (what you're making) + a More ▾ menu for
                the occasional finished-poster / edit workflows. Sources are picked
                per-picker inside each page. */}
            <div className="mt-6 flex flex-wrap items-center gap-3.5">
                <div className="flex gap-1 p-1 rounded-lg bg-surface-inset border border-border max-w-full overflow-x-auto">
                    {BUILD_TABS.map(t => {
                        const on = tab === t.key;
                        return (
                            <button
                                key={t.key}
                                type="button"
                                onClick={() => setTab(t.key)}
                                className={`inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap px-3 sm:px-4 py-2 rounded-md text-dense transition-colors ${
                                    on
                                        ? 'bg-primary text-on-color font-semibold'
                                        : 'text-fg-muted hover:text-fg'
                                }`}
                            >
                                <span className="font-mono text-micro opacity-80">{t.ar}</span>
                                {t.label}
                            </button>
                        );
                    })}
                </div>
            </div>

            {/* Stage 3 + 4 panels */}
            {isRenderTab && (
                <RenderPanel
                    artBySource={artBySource}
                    seasonArt={isSeasonPoster ? seasonArt : null}
                    loadingArt={loadingArt}
                    backdrop={backdrop}
                    setBackdrop={setBackdropExclusive}
                    customBackdrop={customBackdrop}
                    setCustomBackdrop={setCustomBackdropExclusive}
                    backdropSource={backdropSource}
                    setBackdropSource={setBackdropSource}
                    logoSource={logoSource}
                    setLogoSource={setLogoSource}
                    logo={logo}
                    setLogo={setLogo}
                    customLogo={customLogo}
                    setCustomLogo={setCustomLogoExclusive}
                    logoScale={logoScale}
                    setLogoScale={setLogoScale}
                    logoYOffset={logoYOffset}
                    setLogoYOffset={setLogoYOffset}
                    whitenLogo={effectiveWhiten}
                    setWhitenLogo={setWhitenLogo}
                    flatWhite={flatWhite}
                    setFlatWhite={setFlatWhite}
                    logo3d={logo3d}
                    setLogo3d={setLogo3d}
                    invertLogo={invertLogo}
                    setInvertLogo={setInvertLogo}
                    logoTouchUpUrl={processedBase?.dataUrl || null}
                    onLogoFlip={setLogoFlipB64}
                    onLogoErase={setLogoEraseB64}
                    logoFlipB64={logoFlipB64}
                    logoEraseB64={logoEraseB64}
                    processedLogo={overlayLogo}
                    fitMode={fitMode}
                    setFitMode={setFitModeClamped}
                    crop={crop}
                    setCrop={setCrop}
                    vPos={vPos}
                    setVPos={setVPos}
                    zoom={zoom}
                    setZoom={setZoomClamped}
                    mirror={mirror}
                    setMirror={setMirror}
                    vPosLimits={vPosLimits}
                    backdropRatio={backdropRatio}
                    onBackdropRatio={onBackdropRatio}
                    focusX={focusX}
                    onFocusChange={(fx, vp) => {
                        setFocusX(fx);
                        setVPos(vp);
                    }}
                    item={item}
                    config={config}
                    seasonNumber={seasonNumber}
                    setSeasonNumber={setSeasonNumber}
                    bandLabel={bandLabel}
                    setBandLabel={onBandLabel}
                    isSeasonPoster={isSeasonPoster}
                    bulkSeasons={bulkSeasons}
                    setBulkSeasons={setBulkSeasons}
                    onBulkSeasons={runBulkSeasons}
                    bulkProgress={bulkProgress}
                    removeText={removeText}
                    setRemoveText={setRemoveText}
                    brushSize={brushSize}
                    setBrushSize={setBrushSize}
                    maskB64={maskB64}
                    onMaskChange={setMaskB64}
                    previewUrl={previewUrl}
                    previewing={previewing}
                    onPreview={runPreview}
                    onGenerate={runGenerate}
                    onPsdExport={runPsdExport}
                    busy={busy}
                    saveTargets={saveTargets}
                    effectiveKind={effectiveKind}
                    toast={toast}
                />
            )}

            {tab === 'square' && (
                <SquareArtPanel
                    item={item}
                    artBySource={artBySource}
                    loadingArt={loadingArt}
                    saveTargets={saveTargets}
                    toast={toast}
                />
            )}
            {tab === 'background' && (
                <BackgroundArtPanel
                    item={item}
                    artBySource={artBySource}
                    loadingArt={loadingArt}
                    saveTargets={saveTargets}
                    toast={toast}
                />
            )}
            {tab === 'logo' && (
                <LogoAssetPanel
                    item={item}
                    artBySource={artBySource}
                    loadingArt={loadingArt}
                    saveTargets={saveTargets}
                    canErase={!aiUnavailableReason(config)}
                    canDetect={lamaDetectReady(config)}
                    toast={toast}
                />
            )}

            {/* Each tab now renders its own "Recently generated" accordion in its
                right column, so no Builder-level history section is needed. */}
        </>
    );
};
