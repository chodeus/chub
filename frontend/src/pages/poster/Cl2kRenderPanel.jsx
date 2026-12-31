import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import { cl2kMakerAPI } from '../../utils/api/cl2k_maker.js';
import { ensureStreamToken } from '../../utils/api/streamAuth.js';
import { LoadingButton, Toggle } from '../../components/ui/index.js';
import { vPosTip } from './cl2kGeometry.js';
import { GuideOverlay, FrameOverlay, GuidesToggle } from './Cl2kGuides.jsx';
import {
    BAND_LABEL_OPTIONS,
    sortWordmarkFirst,
    customSig,
    useMountedRef,
    pollSeasonsBatch,
    seasonsBatchToast,
    urlForPath,
    parseSeasonList,
    readFileAsDataURL,
    savedToast,
} from './cl2kHelpers.js';
import {
    BACKDROP_SOURCES,
    SourceSelector,
    LogoOverlay,
    PreviewRefreshing,
    SaveTargets,
    StudioAccordion,
    StudioGroupLabel,
    SeasonControls,
    HistorySection,
} from './Cl2kPanelParts.jsx';
import { AiPanel, MaskBrushEditor } from './Cl2kMaskEditor.jsx';
import { CropFramer } from './Cl2kFraming.jsx';
import { UploadArtCard, Picker, useGdriveBrowse, GDrivePicker } from './Cl2kPickers.jsx';
import { LogoSelector } from './Cl2kLogoSelector.jsx';

export const RenderPanel = ({
    artBySource,
    seasonArt,
    loadingArt,
    backdrop,
    setBackdrop,
    customBackdrop,
    setCustomBackdrop,
    backdropSource,
    setBackdropSource,
    logoSource,
    setLogoSource,
    logo,
    setLogo,
    customLogo,
    setCustomLogo,
    logoScale,
    setLogoScale,
    logoYOffset,
    setLogoYOffset,
    whitenLogo,
    setWhitenLogo,
    flatWhite,
    setFlatWhite,
    logo3d,
    setLogo3d,
    invertLogo,
    setInvertLogo,
    logoTouchUpUrl,
    onLogoFlip,
    onLogoErase,
    logoFlipB64,
    logoEraseB64,
    processedLogo,
    fitMode,
    setFitMode,
    crop,
    setCrop,
    vPos,
    setVPos,
    zoom,
    setZoom,
    mirror,
    setMirror,
    vPosLimits,
    backdropRatio,
    onBackdropRatio,
    focusX,
    onFocusChange,
    item,
    config,
    seasonNumber,
    setSeasonNumber,
    bandLabel,
    setBandLabel,
    isSeasonPoster,
    bulkSeasons,
    setBulkSeasons,
    onBulkSeasons,
    bulkProgress,
    removeText,
    setRemoveText,
    brushSize,
    setBrushSize,
    maskB64,
    onMaskChange,
    previewUrl,
    previewing,
    onPreview,
    onGenerate,
    onPsdExport,
    busy,
    saveTargets,
    effectiveKind,
    toast,
}) => {
    // Independent per-picker sources (Option A): the backdrop and the logo each
    // choose their own source, so e.g. a Plex backdrop + a fanart.tv logo works.
    // State lives in the Builder (persisted with the session); switching a picker
    // OFF Upload clears its custom image — one consistent rule everywhere, no
    // invisible "the upload is still what renders" state.
    // 'upload' AND 'gdrive' both seed customBackdrop, so only clear it when
    // switching to a picker-grid source (tmdb/fanart/plex).
    const onBdSource = s => {
        setBackdropSource(s);
        if (s !== 'upload' && s !== 'gdrive') setCustomBackdrop(null);
    };
    const onLogoSource = s => {
        setLogoSource(s);
        // 'gdrive' seeds customLogo the same way 'upload' does (the picked asset
        // is imported as bytes), so neither may clear it on switch-in.
        if (s !== 'upload' && s !== 'gdrive') setCustomLogo(null);
    };

    // Output mode: 'cl2k' = the full CL2K render (gradient + logo + framing +
    // season + border). 'asis' = file a poster built outside CHUB unchanged (just
    // the optional border, no logo/gradient/reframe) — the old "Finished poster"
    // tab, folded in so the Upload/GDrive sources feed it.
    const [outputMode, setOutputMode] = useState('cl2k'); // 'cl2k' | 'asis'
    const isAsis = outputMode === 'asis';
    const bdArt = artBySource[backdropSource] || null;
    const lgArt = artBySource[logoSource] || null;
    const backdrops = bdArt?.backdrops || [];
    const posters = bdArt?.posters || [];
    // Wordmark-first so real title logos beat TMDB's character-art junk.
    const logos = useMemo(() => sortWordmarkFirst(lgArt?.logos || []), [lgArt]);
    const seasonPosters = seasonArt?.posters || [];
    const backdropUrl = customBackdrop?.url || (backdrop ? urlForPath(backdrop) : null);
    // A render input exists — either a picker path or a custom upload. Gates the
    // preview/Generate actions (PSD stays path-only: the backend PSD route can't
    // take uploaded bytes and would silently swap in an auto-picked backdrop).
    const hasBackdrop = !!(backdrop || customBackdrop);
    // Template guide lines over the rendered preview (the PSD's cyan guides).
    const [showGuides, setShowGuides] = useState(true);

    const onBackdropFile = async e => {
        const f = e.target.files?.[0];
        e.target.value = '';
        if (!f) return;
        try {
            const url = await readFileAsDataURL(f);
            setCustomBackdrop({ b64: url.split(',').pop(), url, name: f.name });
        } catch (err) {
            toast.error(err.message || 'Could not read that image');
        }
    };

    // Synced assets that match the current title — auto-populated like the
    // TMDB/fanart/Plex grids (no manual search), fetched lazily the first time a
    // GDrive source is shown and again whenever the title changes. Picking imports
    // the bytes, so the render path downstream is identical to an upload.
    const gdriveQuery = (item.title ?? '').trim();
    const backdropGdrive = useGdriveBrowse({
        kind: 'poster',
        active: backdropSource === 'gdrive',
        query: gdriveQuery,
        onImport: setCustomBackdrop,
    });
    // image_type='logo' is one of the browse endpoint's allowed values, so the
    // logo picker needs no new backend route.
    const logoGdrive = useGdriveBrowse({
        kind: 'logo',
        active: logoSource === 'gdrive',
        query: gdriveQuery,
        onImport: setCustomLogo,
    });

    const bdSel = (
        <SourceSelector value={backdropSource} onChange={onBdSource} sources={BACKDROP_SOURCES} />
    );
    const plexBackdropEmpty =
        backdropSource === 'plex' && bdArt?.reason && !backdrops.length && !posters.length;
    const bdLabel = isAsis ? 'Poster image' : 'Backdrop';

    // ── File-as-is (finished poster) output ────────────────────────────────────
    // File-as-is: take a finished poster (Upload or GDrive grab) and file it with
    // minimal changes — optionally erase the old title (the Send to AI button bakes
    // the cleaned art into the backdrop) and draw a new title — via /retext. At save
    // apply_ai=false, so drawing the label costs no AI. No logo, gradient, or
    // reframe; just the new label + optional CL2K border.
    const [asisBorder, setAsisBorder] = useState(true);
    const [asisLabel, setAsisLabel] = useState(''); // new title drawn on the poster
    const [asisTextY, setAsisTextY] = useState(0.96); // vertical position (CL2K band = 96%)
    const [asisPreview, setAsisPreview] = useState(null); // { b64, sig }
    const [asisPreviewing, setAsisPreviewing] = useState(false);
    const [asisSaving, setAsisSaving] = useState(false);
    // File-as-is "Generate seasons" batch — local busy + "n/total" readout (the
    // full-CL2K batch's busy/bulkProgress are parent props for a different flow).
    const [asisBulkBusy, setAsisBulkBusy] = useState(false);
    const [asisBulkProgress, setAsisBulkProgress] = useState('');
    // Stops the batch poll loop below once this panel is gone (its twin in Builder).
    const asisMountedRef = useMountedRef();

    // Source poster as a data URL, cached on the image's identity — the debounced
    // auto-preview re-runs per keystroke and re-encoding a poster is the whole cost.
    const asisEncodedRef = useRef(null);
    // `signal` is optional — effect callers pass their cleanup aborter's; the
    // user-invoked handlers rely on the mounted ref instead.
    const asisDataUrlFromSource = useCallback(
        async signal => {
            if (!backdrop && !customBackdrop) return null;
            const key = customBackdrop ? customSig(customBackdrop) : backdrop;
            if (asisEncodedRef.current?.key === key) return asisEncodedRef.current.dataUrl;
            // Mint the stream token before building the proxy URL so the client fetch
            // of local Plex art carries it (rather than racing render / BLANK_IMAGE).
            await ensureStreamToken();
            const url = customBackdrop?.url || urlForPath(backdrop);
            if (!url) return null;
            const resp = await fetch(url, { signal });
            // fetch resolves on 4xx/5xx, so without this the error body base64s into
            // /retext as the poster (same guard the sync-cache imports already make).
            if (!resp.ok) throw new Error(`Could not load the poster image (${resp.status})`);
            const dataUrl = await readFileAsDataURL(await resp.blob());
            asisEncodedRef.current = { key, dataUrl };
            return dataUrl;
        },
        [backdrop, customBackdrop]
    );

    // Send to AI — erase the masked text from the backdrop via the configured
    // inpainter, then adopt the cleaned image as the (custom) backdrop so the
    // preview re-renders with the text gone. The brush mask is dropped (the text
    // is erased, and swapping the image clears the canvas), so a later Generate
    // does NOT re-run AI. This is the only paid step in the Full CL2K flow.
    const aiProvider = config?.ai_provider || 'none';
    const [aiErasing, setAiErasing] = useState(false);
    // Prompt defaults to the module-settings ai_prompt, editable per-erase.
    // Derived (not seeded via an effect) so it tracks config until the user types
    // — null means "untouched, show the default"; '' means they cleared it.
    const [aiPromptEdit, setAiPrompt] = useState(null);
    const aiPrompt = aiPromptEdit ?? (config?.ai_prompt || '');
    const runBackdropErase = useCallback(async () => {
        if (!backdropUrl || !maskB64 || aiProvider === 'none') return;
        setAiErasing(true);
        try {
            // Custom uploads are sent as bytes (we already hold the b64); a remote
            // CDN backdrop is sent as a path for the backend to fetch — the browser
            // can't fetch image.tmdb.org directly (no CORS header).
            const source = customBackdrop?.b64
                ? { image_b64: customBackdrop.b64 }
                : { image_path: backdrop };
            const resp = await cl2kMakerAPI.retext({
                ...source,
                mask_b64: maskB64,
                apply_ai: true,
                prompt: aiPrompt || config?.ai_prompt || '',
                label_text: '',
                border: false,
                preview: true,
                keep_size: true,
                kind: isSeasonPoster ? 'season' : effectiveKind,
                season_number: isSeasonPoster ? Number(seasonNumber) : null,
                title: item.title,
                tmdb_id: item.tmdb_id,
                year: item.year,
                tvdb_id: item.tvdb_id,
                imdb_id: item.imdb_id,
            });
            const erased = resp?.data?.preview_b64;
            if (erased) {
                setCustomBackdrop({
                    b64: erased,
                    url: `data:image/jpeg;base64,${erased}`,
                    name: customBackdrop?.name || 'erased.jpg',
                });
                onMaskChange(null);
                toast.success('Text erased — check the preview, then Generate & save.');
            } else {
                toast.error('AI returned no image');
            }
        } catch (err) {
            toast.error(err.message || 'AI erase failed');
        } finally {
            setAiErasing(false);
        }
    }, [
        backdropUrl,
        backdrop,
        maskB64,
        aiProvider,
        aiPrompt,
        config,
        isSeasonPoster,
        seasonNumber,
        effectiveKind,
        item,
        customBackdrop,
        setCustomBackdrop,
        onMaskChange,
        toast,
    ]);

    // Detect text — OCR the current backdrop into a prefill mask for the brush
    // canvas. Source bytes go the same way /retext gets them: the upload's b64
    // when we hold it, else the stored art path for the backend to fetch — the
    // browser can't fetch image.tmdb.org directly (no CORS header).
    // Returns the white-on-black mask PNG (b64) for BrushMask to composite in, or
    // null after toasting — it never runs the removal itself.
    const runDetectText = useCallback(async () => {
        if (!backdropUrl) return null;
        try {
            const source = customBackdrop?.b64
                ? { image_b64: customBackdrop.b64 }
                : { image_path: backdrop };
            const resp = await cl2kMakerAPI.detectText({ ...source, min_score: 0.5 });
            if (!resp?.data?.regions?.length) {
                toast.info('No text found');
                return null;
            }
            return resp?.data?.mask || null;
        } catch (err) {
            toast.error(err.message || 'Text detection failed');
            return null;
        }
    }, [backdropUrl, backdrop, customBackdrop, toast]);

    // Tighten to letters — colour-key the CURRENT brushed block down to just the
    // title glyph strokes, so the AI erase fills thin gaps (sharp) instead of one
    // big block (blurry). `maskDataUrl` is BrushMask's live canvas; the backend
    // returns the tightened white-on-black mask for it to repaint, or a "kept"
    // flag when no solid-coloured title could be isolated.
    const runTightenText = useCallback(
        async maskDataUrl => {
            if (!backdropUrl || !maskDataUrl) return null;
            try {
                const source = customBackdrop?.b64
                    ? { image_b64: customBackdrop.b64 }
                    : { image_path: backdrop };
                const resp = await cl2kMakerAPI.tightenMask({ ...source, mask_b64: maskDataUrl });
                if (!resp?.data?.tightened) {
                    toast.info(resp?.data?.reason || 'Couldn’t isolate letters — kept your mask');
                    return null;
                }
                // Tighten REPLACES the brushed block, so signal it: the user
                // should eyeball the new mask before erasing (multi-coloured,
                // white and outlined titles all key; tone-on-tone badges keep
                // the block).
                toast.success('Tightened to the letters — check the mask before erasing');
                return resp?.data?.mask || null;
            } catch (err) {
                toast.error(err.message || 'Tighten failed');
                return null;
            }
        },
        [backdropUrl, backdrop, customBackdrop, toast]
    );

    // Identity passed to /retext (filename + Plex match). Season info comes from
    // the Poster tab's own season controls, so there's no separate field here.
    const asisIds = useMemo(
        () => ({
            kind: isSeasonPoster ? 'season' : effectiveKind,
            season_number: isSeasonPoster ? Number(seasonNumber) : null,
            title: item.title,
            tmdb_id: item.tmdb_id,
            year: item.year,
            tvdb_id: item.tvdb_id,
            imdb_id: item.imdb_id,
        }),
        [isSeasonPoster, seasonNumber, effectiveKind, item]
    );

    // The EXPLICIT label override sent to /retext — a banner (e.g. COMPLETE LIMITED
    // SERIES) wins, else the free-text "New title" (only for non-season posters).
    // The SEASON N / Specials band is NOT spelled out here: the backend derives it
    // from season_number (season_band_text is the single source of truth), so an
    // empty label on a season poster tells it to draw the season band.
    const asisExplicitLabel = useMemo(
        () => bandLabel || (isSeasonPoster ? '' : asisLabel),
        [bandLabel, isSeasonPoster, asisLabel]
    );

    // Signature of the inputs that affect the as-is render. season_number is in here
    // because the backend derives the band from it, so changing the season must drop
    // the stale preview. A rendered preview is shown only while the sig still matches.
    const asisSig = useMemo(
        () =>
            JSON.stringify([
                backdropUrl,
                asisExplicitLabel,
                isSeasonPoster ? Number(seasonNumber) : null,
                asisTextY,
                asisBorder,
            ]),
        [backdropUrl, asisExplicitLabel, isSeasonPoster, seasonNumber, asisTextY, asisBorder]
    );

    // apply_ai=false: draws the (optional) new label + border on whatever the
    // backdrop currently is (the Send to AI button has already baked any erase in),
    // so this never spends AI credits.
    const runAsisPreview = useCallback(async () => {
        try {
            // Inside the try: the source read fetches + encodes, so it can reject.
            const image_b64 = await asisDataUrlFromSource();
            // Re-checked after every await — the panel unmounts on a build-tab
            // switch, and a settled read must not start work on the dead one.
            if (!asisMountedRef.current || !image_b64) return;
            setAsisPreviewing(true);
            const resp = await cl2kMakerAPI.retext({
                image_b64,
                mask_b64: null,
                apply_ai: false,
                label_text: asisExplicitLabel,
                text_y: asisTextY,
                border: asisBorder,
                preview: true,
                ...asisIds,
            });
            if (asisMountedRef.current)
                setAsisPreview({ b64: resp?.data?.preview_b64 || null, sig: asisSig });
        } catch (err) {
            if (asisMountedRef.current) toast.error(err.message || 'Preview failed');
        } finally {
            if (asisMountedRef.current) setAsisPreviewing(false);
        }
    }, [
        asisMountedRef,
        asisDataUrlFromSource,
        asisExplicitLabel,
        asisTextY,
        asisBorder,
        asisIds,
        asisSig,
        toast,
    ]);

    const runAsisSave = useCallback(async () => {
        try {
            const image_b64 = await asisDataUrlFromSource();
            if (!asisMountedRef.current || !image_b64) return;
            setAsisSaving(true);
            const resp = await cl2kMakerAPI.retext({
                image_b64,
                mask_b64: null,
                apply_ai: false,
                label_text: asisExplicitLabel,
                text_y: asisTextY,
                border: asisBorder,
                preview: false,
                ...asisIds,
                ...saveTargets.fields,
            });
            // The save completed — feedback fires even if the tab switched.
            savedToast(toast, resp?.data);
        } catch (err) {
            toast.error(err.message || 'Save failed');
        } finally {
            if (asisMountedRef.current) setAsisSaving(false);
        }
    }, [
        asisMountedRef,
        asisDataUrlFromSource,
        asisExplicitLabel,
        asisTextY,
        asisBorder,
        asisIds,
        saveTargets.fields,
        toast,
    ]);

    // File-as-is "Generate seasons": re-file the one source poster once per season,
    // each with its own SEASON-N band (the backend derives the label). Runs in the
    // background and polls progress, mirroring the full-CL2K season batch.
    const runAsisBulkSeasons = useCallback(async () => {
        const nums = parseSeasonList(bulkSeasons);
        if (!nums.length) {
            toast.error('Enter season numbers, e.g. 1,2,3');
            return;
        }
        try {
            const image_b64 = await asisDataUrlFromSource();
            if (!asisMountedRef.current) return;
            if (!image_b64) throw new Error('Upload or grab a poster first.');
            setAsisBulkBusy(true);
            setAsisBulkProgress(`0/${nums.length}`);
            const resp = await cl2kMakerAPI.retextSeasons({
                image_b64,
                seasons: nums,
                title: item.title,
                tmdb_id: item.tmdb_id,
                year: item.year,
                tvdb_id: item.tvdb_id,
                imdb_id: item.imdb_id,
                text_y: asisTextY,
                border: asisBorder,
                ...saveTargets.fields,
            });
            // The batch is already running server-side; unmounting just stops us
            // watching it, exactly as the poll loop's own mounted check does.
            if (!asisMountedRef.current) return;
            const jobId = resp?.data?.job_id;
            if (!jobId) throw new Error(resp?.message || 'Could not start season batch');

            const d = await pollSeasonsBatch(jobId, asisMountedRef, setAsisBulkProgress);
            if (d) seasonsBatchToast(toast, d); // null = unmounted, outcome unknown
        } catch (err) {
            if (asisMountedRef.current) toast.error(err.message || 'Season generation failed');
        } finally {
            if (asisMountedRef.current) {
                setAsisBulkBusy(false);
                setAsisBulkProgress('');
            }
        }
    }, [
        asisMountedRef,
        bulkSeasons,
        asisDataUrlFromSource,
        item,
        asisTextY,
        asisBorder,
        saveTargets.fields,
        toast,
    ]);

    const asisFresh = !!(asisPreview?.b64 && asisPreview.sig === asisSig);
    const asisShownSrc = asisFresh ? `data:image/jpeg;base64,${asisPreview.b64}` : backdropUrl;

    // Latest as-is render inputs, read inside the debounced effect without making
    // its identity a trigger (the effect fires off asisSig). Mirrors baseRequestRef
    // for the full render.
    const asisPreviewInputsRef = useRef(null);
    useEffect(() => {
        asisPreviewInputsRef.current = {
            fromSource: asisDataUrlFromSource,
            label_text: asisExplicitLabel,
            text_y: asisTextY,
            border: asisBorder,
            ids: asisIds,
            sig: asisSig,
        };
    }, [asisDataUrlFromSource, asisExplicitLabel, asisTextY, asisBorder, asisIds, asisSig]);

    // Auto-render the as-is preview shortly after a label/position/border change
    // settles, so typing a New title (or setting a season/banner) shows on the
    // preview without a manual click — matching the full render's auto-preview.
    // apply_ai stays false (the Send to AI erase is a separate, paid step), so
    // this never spends AI credits.
    useEffect(() => {
        if (!isAsis || !hasBackdrop) return undefined;
        let cancelled = false;
        // Abort as well as flag: `cancelled` only stops the setState, it leaves the
        // source fetch + retext running (same idiom as the base auto-render above).
        const aborter = new AbortController();
        const handle = setTimeout(async () => {
            const p = asisPreviewInputsRef.current;
            try {
                const image_b64 = await p.fromSource(aborter.signal);
                if (cancelled || !image_b64) return;
                setAsisPreviewing(true);
                const resp = await cl2kMakerAPI.retext(
                    {
                        image_b64,
                        mask_b64: null,
                        apply_ai: false,
                        label_text: p.label_text,
                        text_y: p.text_y,
                        border: p.border,
                        preview: true,
                        ...p.ids,
                    },
                    { signal: aborter.signal }
                );
                if (!cancelled)
                    setAsisPreview({ b64: resp?.data?.preview_b64 || null, sig: p.sig });
            } catch {
                /* auto-render stays quiet; the Preview button surfaces errors */
            } finally {
                if (!cancelled) setAsisPreviewing(false);
            }
        }, 300);
        return () => {
            cancelled = true;
            aborter.abort();
            clearTimeout(handle);
        };
    }, [asisSig, isAsis, hasBackdrop]);

    const fileNameHint = `${item.title || `TMDB ${item.tmdb_id}`}${
        item.year ? ` (${item.year})` : ''
    }.jpg`;
    return (
        <section className="mt-4 flex flex-col gap-4">
            {/* Output mode — full CL2K render vs. file the image as-is. A second
                segmented pill tucked under the asset tabs, plus a filename hint. */}
            <div className="flex flex-wrap items-center gap-3.5">
                <div className="flex gap-1 p-1 rounded-lg bg-surface-inset border border-border">
                    <button
                        type="button"
                        onClick={() => setOutputMode('cl2k')}
                        className={`px-3.5 py-2 rounded-md text-dense transition-colors ${
                            outputMode === 'cl2k'
                                ? 'bg-primary text-on-color font-semibold'
                                : 'text-fg-muted hover:text-fg'
                        }`}
                    >
                        Full CL2K render
                    </button>
                    <button
                        type="button"
                        onClick={() => {
                            setOutputMode('asis');
                            // As-is files a manually-uploaded image only — drop any
                            // picker-path backdrop so a stale selection can't leak in.
                            setBackdropSource('upload');
                            setBackdrop(null);
                        }}
                        className={`px-3.5 py-2 rounded-md text-dense transition-colors ${
                            outputMode === 'asis'
                                ? 'bg-primary text-on-color font-semibold'
                                : 'text-fg-muted hover:text-fg'
                        }`}
                    >
                        File as-is
                    </button>
                </div>
                <span className="ml-auto font-mono text-meta text-fg-subtle truncate">
                    → {fileNameHint}
                </span>
            </div>

            {isAsis ? (
                /* FILE-AS-IS single-column panel (mock cl2k-12). */
                <div className="grid grid-cols-1 md:grid-cols-[280px_minmax(0,1fr)] gap-6 items-start bg-surface border border-border rounded-lg p-5 max-w-[820px]">
                    <div className="flex flex-col gap-2">
                        <StudioGroupLabel>Preview</StudioGroupLabel>
                        <div className="relative aspect-[2/3] bg-black rounded-lg overflow-hidden flex items-center justify-center border border-border">
                            {hasBackdrop && asisShownSrc ? (
                                <img
                                    src={asisShownSrc}
                                    alt="Finished poster preview"
                                    className="w-full h-full object-contain"
                                />
                            ) : (
                                <span className="text-xs text-fg-subtle px-4 text-center">
                                    Upload a finished poster to start.
                                </span>
                            )}
                            <PreviewRefreshing active={asisPreviewing} />
                        </div>
                        <LoadingButton
                            onClick={runAsisPreview}
                            loading={asisPreviewing}
                            disabled={!hasBackdrop}
                            icon="visibility"
                            size="small"
                            variant="secondary"
                        >
                            Preview
                        </LoadingButton>
                    </div>
                    <div className="flex flex-col gap-4">
                        <div>
                            <h2 className="font-display text-heading font-semibold text-fg">
                                Re-file an existing poster
                            </h2>
                            <p className="text-xs text-fg-subtle mt-1">
                                Upload a finished poster and save it under DAPS naming — no CL2K
                                render.
                            </p>
                        </div>
                        <UploadArtCard
                            label="Poster image"
                            custom={customBackdrop}
                            onFile={onBackdropFile}
                            onClear={() => setCustomBackdrop(null)}
                        />
                        {item.kind === 'show' && (
                            <label className="flex items-center gap-2 text-sm text-fg-muted">
                                <span className="w-28">Season number</span>
                                <input
                                    type="number"
                                    min="0"
                                    value={seasonNumber}
                                    onChange={e => setSeasonNumber(e.target.value)}
                                    placeholder="blank = none, 0 = Specials"
                                    className="flex-1 bg-surface border border-border rounded px-2 py-1 text-sm text-fg"
                                />
                            </label>
                        )}
                        {item.kind === 'show' && (
                            <div className="flex flex-col gap-1">
                                <div className="flex items-center gap-2">
                                    <span className="w-28 text-sm text-fg-muted">All seasons</span>
                                    <input
                                        type="text"
                                        value={bulkSeasons}
                                        onChange={e => setBulkSeasons(e.target.value)}
                                        placeholder="Generate all: 1,2,3"
                                        className="flex-1 bg-surface border border-border rounded px-2 py-1 text-sm text-fg"
                                    />
                                    <LoadingButton
                                        onClick={runAsisBulkSeasons}
                                        loading={asisBulkBusy}
                                        disabled={!hasBackdrop || saveTargets.noTarget}
                                        variant="secondary"
                                        icon="grid_view"
                                        size="small"
                                    >
                                        Generate seasons
                                    </LoadingButton>
                                    {asisBulkBusy && asisBulkProgress && (
                                        <span className="text-xs text-fg-muted tabular-nums whitespace-nowrap">
                                            {asisBulkProgress}
                                        </span>
                                    )}
                                </div>
                                <p className="text-xs text-fg-subtle">
                                    Files this poster once per season with its own SEASON N band
                                    (Season 0 = Specials). Runs in the background — the count
                                    updates as each season is saved.
                                </p>
                            </div>
                        )}
                        {item.kind !== 'collection' && (
                            <label className="flex items-center gap-2 text-sm text-fg-muted">
                                <span className="w-28">Banner</span>
                                <select
                                    value={bandLabel}
                                    onChange={e => setBandLabel(e.target.value)}
                                    className="flex-1 bg-surface border border-border rounded px-2 py-1 text-sm text-fg"
                                >
                                    {BAND_LABEL_OPTIONS.map(o => (
                                        <option key={o.value} value={o.value}>
                                            {o.label}
                                        </option>
                                    ))}
                                </select>
                            </label>
                        )}
                        <label className="flex flex-col gap-1 text-sm text-fg-muted">
                            <span>New title (fallback — used when no season or banner is set)</span>
                            <input
                                type="text"
                                value={asisLabel}
                                onChange={e => setAsisLabel(e.target.value)}
                                disabled={isSeasonPoster || !!bandLabel}
                                placeholder="leave blank to keep the poster as-is"
                                className="bg-surface border border-border rounded px-2 py-1 text-sm text-fg disabled:opacity-50"
                            />
                        </label>
                        <label className="flex items-center gap-2 text-sm text-fg-muted">
                            <span className="w-20">Position</span>
                            <input
                                type="range"
                                min="0"
                                max="100"
                                value={Math.round(asisTextY * 100)}
                                onChange={e => setAsisTextY(Number(e.target.value) / 100)}
                                className="flex-1"
                            />
                            <span className="w-10 text-right font-mono text-xs text-fg-subtle">
                                {Math.round(asisTextY * 100)}%
                            </span>
                        </label>
                        <p className="text-xs text-fg-subtle">
                            Drawn in the CL2K font at 96% — the locked CL2K band position (the
                            season/specials line). Set a Season number (draws SEASON N / SPECIALS);
                            a Banner overrides it (e.g. COMPLETE LIMITED SERIES). The New title box
                            is the fallback when neither is set. Brush over the old text and{' '}
                            <span className="text-fg-muted">Send to AI</span> first to remove it.
                        </p>
                        <div className="flex items-center justify-between gap-3">
                            <span className="text-sm text-fg font-medium">
                                Add CL2K white border
                            </span>
                            <Toggle
                                checked={asisBorder}
                                onChange={setAsisBorder}
                                label="Add CL2K white border"
                            />
                        </div>
                        <p className="text-xs text-fg-subtle">
                            The DAPS default 26px white frame (per the CL2K PSD). Uncheck only if
                            this poster already has the required border.
                        </p>
                        <SaveTargets targets={saveTargets} />
                        <LoadingButton
                            onClick={runAsisSave}
                            loading={asisSaving}
                            disabled={!hasBackdrop || saveTargets.noTarget}
                            icon="save"
                        >
                            Save as {fileNameHint}
                        </LoadingButton>
                        <p className="text-xs text-fg-subtle">
                            .psd export is unavailable for as-is files — the original is copied,
                            renamed, and optionally bordered.
                        </p>
                    </div>
                </div>
            ) : (
                /* FULL CL2K STUDIO — 3-column grid (mock cl2k-02). */
                <div className="grid grid-cols-1 xl:grid-cols-[320px_minmax(0,1fr)_300px] gap-4 items-start">
                    {/* LEFT: source pickers */}
                    <section className="bg-surface border border-border rounded-lg p-4 flex flex-col gap-[18px]">
                        {!isAsis && seasonPosters.length > 0 && (
                            <Picker
                                label="Season poster (tmdb)"
                                items={seasonPosters}
                                loading={false}
                                selected={backdrop}
                                onSelect={setBackdrop}
                                aspect="aspect-[2/3]"
                                emptyText="No TMDB season posters."
                            />
                        )}
                        {/* Source. As-is = a plain manual upload (no source selector).
                        Otherwise source-selectable: 'Upload' swaps the grid for a
                        custom-image dropzone; 'GDrive' for the sync-cache picker;
                        official posters from the same source appear below. */}
                        {isAsis ? (
                            <UploadArtCard
                                label="Poster image"
                                custom={customBackdrop}
                                onFile={onBackdropFile}
                                onClear={() => setCustomBackdrop(null)}
                            />
                        ) : backdropSource === 'upload' ? (
                            <UploadArtCard
                                label={bdLabel}
                                headerRight={bdSel}
                                custom={customBackdrop}
                                onFile={onBackdropFile}
                                onClear={() => setCustomBackdrop(null)}
                            />
                        ) : backdropSource === 'gdrive' ? (
                            <GDrivePicker
                                kind="poster"
                                gdrive={backdropGdrive}
                                label={bdLabel}
                                headerRight={bdSel}
                                custom={customBackdrop}
                                onClear={() => setCustomBackdrop(null)}
                            />
                        ) : (
                            <>
                                <Picker
                                    label={bdLabel}
                                    headerRight={bdSel}
                                    items={backdrops}
                                    loading={loadingArt}
                                    selected={backdrop}
                                    onSelect={setBackdrop}
                                    aspect="aspect-video"
                                    emptyText={
                                        plexBackdropEmpty
                                            ? bdArt.reason
                                            : 'No backdrops from this source.'
                                    }
                                />
                                {posters.length > 0 && (
                                    <Picker
                                        label="Poster"
                                        items={posters}
                                        loading={loadingArt}
                                        selected={backdrop}
                                        onSelect={setBackdrop}
                                        aspect="aspect-[2/3]"
                                        emptyText="No posters from this source."
                                    />
                                )}
                            </>
                        )}

                        {/* Logo source picker (grid + source tabs only — controls live
                        in the right column). */}
                        <LogoSelector
                            variant="picker"
                            label="Logo"
                            logos={logos}
                            loading={loadingArt}
                            selected={logo}
                            onSelect={setLogo}
                            customLogo={customLogo}
                            onCustomChange={setCustomLogo}
                            gdrive={logoGdrive}
                            scale={logoScale}
                            onScale={setLogoScale}
                            yOffset={logoYOffset}
                            onYOffset={setLogoYOffset}
                            whiten={whitenLogo}
                            onWhiten={setWhitenLogo}
                            flat={flatWhite}
                            onFlat={setFlatWhite}
                            logo3d={logo3d}
                            onLogo3d={setLogo3d}
                            invert={invertLogo}
                            onInvert={setInvertLogo}
                            touchUpUrl={logoTouchUpUrl}
                            onFlipMask={onLogoFlip}
                            source={logoSource}
                            onSource={onLogoSource}
                            emptyText={
                                logoSource === 'plex' && lgArt?.reason && !logos.length
                                    ? lgArt.reason
                                    : 'No logos from this source — switch source or Upload, or a text wordmark is used as fallback.'
                            }
                        />
                    </section>

                    {/* CENTER: large persistent preview + actions (never moves). The
                        crop framer lives in the right-column Framing group. */}
                    <section className="xl:sticky xl:top-0 self-start flex flex-col items-center gap-[13px]">
                        {/* Width-driven on phones — a viewport-height floor there
                            just letterboxes the poster and pushes the controls
                            off the bottom. Height leads from md up. */}
                        <div className="relative aspect-[2/3] w-full max-w-full md:w-auto md:h-[clamp(640px,80vh,880px)] bg-black rounded-[10px] overflow-hidden flex items-center justify-center border border-border shadow-lg">
                            {hasBackdrop && previewUrl ? (
                                <>
                                    <img
                                        src={previewUrl}
                                        alt="CL2K preview"
                                        className="w-full h-full object-contain"
                                    />
                                    {processedLogo && (
                                        <LogoOverlay
                                            logo={processedLogo}
                                            scale={logoScale}
                                            yOffset={logoYOffset}
                                            kind={item.kind}
                                        />
                                    )}
                                    <FrameOverlay />
                                    {showGuides && <GuideOverlay />}
                                    <PreviewRefreshing active={previewing} />
                                </>
                            ) : (
                                <span className="text-xs text-fg-subtle px-4 text-center">
                                    {!hasBackdrop
                                        ? 'Select a backdrop to start.'
                                        : previewing
                                          ? 'Rendering preview…'
                                          : 'Preview unavailable — tap Refresh.'}
                                </span>
                            )}
                        </div>

                        {/* Primary actions */}
                        <div className="flex gap-2 w-full max-w-[420px] flex-wrap">
                            <LoadingButton
                                onClick={onGenerate}
                                loading={busy}
                                disabled={!hasBackdrop || saveTargets.noTarget}
                                icon="save"
                                className="flex-1 min-w-[150px]"
                            >
                                Generate &amp; save
                            </LoadingButton>
                            <LoadingButton
                                onClick={onPreview}
                                loading={previewing}
                                disabled={!hasBackdrop}
                                icon="refresh"
                                variant="secondary"
                            >
                                Preview
                            </LoadingButton>
                            <LoadingButton
                                onClick={onPsdExport}
                                loading={busy}
                                disabled={!backdrop}
                                variant="secondary"
                                icon="layers"
                            >
                                .psd
                            </LoadingButton>
                        </div>

                        {backdropUrl && (
                            <div className="flex gap-2 w-full max-w-[420px]">
                                <a
                                    href={backdropUrl}
                                    download
                                    className="flex-1 inline-flex items-center justify-center gap-1.5 px-3 py-1.5 rounded-md text-xs border border-border text-fg-muted hover:border-primary"
                                    title="Download the backdrop to clean externally (Firefly/Photoshop), then re-import via the backdrop Upload source"
                                >
                                    <span className="material-symbols-outlined text-base">
                                        download
                                    </span>
                                    Download backdrop
                                </a>
                            </div>
                        )}

                        {/* Save targets + Generate handoff hint */}
                        <div className="w-full max-w-[420px] flex flex-col gap-2">
                            <SaveTargets targets={saveTargets} />
                            <p className="text-xs text-fg-subtle">
                                Handoff: download the backdrop, clean it in Firefly/Photoshop, then
                                bring it back via the backdrop{' '}
                                <span className="text-fg-muted">Upload</span> source.
                            </p>
                        </div>
                    </section>

                    {/* RIGHT: framing + logo controls + accordions */}
                    <section className="bg-surface border border-border rounded-lg p-4 flex flex-col gap-3.5">
                        {/* FRAMING — always visible (Zoom / Vertical position +
                            guides). The sliders only call setZoom/setVPos/onFocusChange
                            — all RenderPanel props — so no CropFramer drag math moves. */}
                        <div className="flex flex-col gap-3">
                            <StudioGroupLabel>Framing</StudioGroupLabel>
                            {backdropUrl && (
                                <CropFramer
                                    compact
                                    imageUrl={backdropUrl}
                                    fitMode={fitMode}
                                    setFitMode={setFitMode}
                                    crop={crop}
                                    setCrop={setCrop}
                                    focusX={focusX}
                                    vPos={vPos}
                                    zoom={zoom}
                                    mirror={mirror}
                                    setMirror={setMirror}
                                    ratio={backdropRatio}
                                    onRatio={onBackdropRatio}
                                    onChange={onFocusChange}
                                />
                            )}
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
                            <div
                                title={vPosTip(vPosLimits, {
                                    oneSided: fitMode !== 'cover',
                                    frame: '2:3 crop',
                                })}
                            >
                                <div className="flex justify-between mb-1.5">
                                    <span
                                        className={`text-sm ${
                                            vPosLimits.dead ? 'text-fg-subtle' : 'text-fg-muted'
                                        }`}
                                    >
                                        Vertical position
                                    </span>
                                    <span className="font-mono text-xs text-fg-subtle">
                                        {vPosLimits.dead ? '—' : Math.round((vPos ?? 0) * 100)}
                                    </span>
                                </div>
                                <input
                                    type="range"
                                    // Bounds are the travel the renderer can honour at
                                    // this ratio/zoom — see vPosBounds.
                                    min={vPosLimits.min}
                                    max={vPosLimits.dead ? 1 : vPosLimits.max}
                                    step="0.01"
                                    value={vPos}
                                    disabled={vPosLimits.dead}
                                    onChange={e => setVPos(Number(e.target.value))}
                                    className="w-full disabled:opacity-40"
                                />
                            </div>
                            <div className="flex items-center justify-between">
                                <span className="text-sm text-fg-muted">CL2K guides</span>
                                <GuidesToggle show={showGuides} onChange={setShowGuides} />
                            </div>
                        </div>

                        {/* LOGO controls — always visible (colour mode + sliders +
                            invert). Touch-up brush lives in its own accordion below. */}
                        <div className="h-px bg-border" />
                        <div className="flex flex-col gap-3">
                            <StudioGroupLabel>Logo</StudioGroupLabel>
                            <LogoSelector
                                variant="controls"
                                label="Logo"
                                logos={logos}
                                loading={loadingArt}
                                selected={logo}
                                onSelect={setLogo}
                                customLogo={customLogo}
                                onCustomChange={setCustomLogo}
                                scale={logoScale}
                                onScale={setLogoScale}
                                yOffset={logoYOffset}
                                onYOffset={setLogoYOffset}
                                whiten={whitenLogo}
                                onWhiten={setWhitenLogo}
                                flat={flatWhite}
                                onFlat={setFlatWhite}
                                logo3d={logo3d}
                                onLogo3d={setLogo3d}
                                invert={invertLogo}
                                onInvert={setInvertLogo}
                                touchUpUrl={logoTouchUpUrl}
                                onFlipMask={onLogoFlip}
                                source={logoSource}
                                onSource={onLogoSource}
                            />
                        </div>

                        {/* SEASON · BANNER — season-number always visible; bulk in an
                            accordion below. Banner select for non-collections. */}
                        {(item.kind === 'show' || item.kind !== 'collection') && (
                            <>
                                <div className="h-px bg-border" />
                                <div className="flex flex-col gap-3">
                                    <StudioGroupLabel>Season · Banner</StudioGroupLabel>
                                    {item.kind === 'show' && (
                                        <SeasonControls
                                            variant="season"
                                            seasonNumber={seasonNumber}
                                            setSeasonNumber={setSeasonNumber}
                                            bulkSeasons={bulkSeasons}
                                            setBulkSeasons={setBulkSeasons}
                                            onBulkSeasons={onBulkSeasons}
                                            bulkProgress={bulkProgress}
                                            busy={busy}
                                        />
                                    )}
                                    {item.kind !== 'collection' && (
                                        <div>
                                            <label className="flex items-center gap-2 text-sm text-fg-muted">
                                                <span className="w-28 text-fg font-medium">
                                                    Banner
                                                </span>
                                                <select
                                                    value={bandLabel}
                                                    onChange={e => setBandLabel(e.target.value)}
                                                    className="flex-1 bg-surface border border-border rounded px-2 py-1 text-sm text-fg"
                                                >
                                                    {BAND_LABEL_OPTIONS.map(o => (
                                                        <option key={o.value} value={o.value}>
                                                            {o.label}
                                                        </option>
                                                    ))}
                                                </select>
                                            </label>
                                            <p className="text-xs text-fg-subtle mt-2">
                                                Optional bottom banner in the CL2K label band (e.g.
                                                a limited series). On a season poster it replaces
                                                the SEASON N text — the file is still saved as the
                                                season poster.
                                            </p>
                                        </div>
                                    )}
                                </div>
                            </>
                        )}

                        {/* ACCORDION: AI text removal */}
                        <StudioAccordion title="AI text removal" dot={removeText}>
                            <AiPanel
                                config={config}
                                removeText={removeText}
                                setRemoveText={setRemoveText}
                                brushSize={brushSize}
                                setBrushSize={setBrushSize}
                                backdropUrl={backdropUrl}
                                mask={maskB64}
                                onMaskChange={onMaskChange}
                                hasMask={!!maskB64}
                                aiBusy={aiErasing}
                                onSendToAi={runBackdropErase}
                                aiPrompt={aiPrompt}
                                setAiPrompt={setAiPrompt}
                                onDetectText={runDetectText}
                                onTightenText={runTightenText}
                            />
                        </StudioAccordion>

                        {/* ACCORDION: Logo touch-up (B/W brush over the processed logo) */}
                        {logoTouchUpUrl && whitenLogo && (
                            <StudioAccordion title="Logo touch-up">
                                <LogoSelector
                                    variant="touchup"
                                    label="Logo"
                                    logos={logos}
                                    loading={loadingArt}
                                    selected={logo}
                                    onSelect={setLogo}
                                    customLogo={customLogo}
                                    onCustomChange={setCustomLogo}
                                    scale={logoScale}
                                    onScale={setLogoScale}
                                    yOffset={logoYOffset}
                                    onYOffset={setLogoYOffset}
                                    whiten={whitenLogo}
                                    onWhiten={setWhitenLogo}
                                    flat={flatWhite}
                                    onFlat={setFlatWhite}
                                    logo3d={logo3d}
                                    onLogo3d={setLogo3d}
                                    invert={invertLogo}
                                    onInvert={setInvertLogo}
                                    touchUpUrl={logoTouchUpUrl}
                                    onFlipMask={onLogoFlip}
                                    flipMask={logoFlipB64}
                                    source={logoSource}
                                    onSource={onLogoSource}
                                />
                            </StudioAccordion>
                        )}

                        {/* ACCORDION: Eraser (brush parts of the logo to transparent) */}
                        {logoTouchUpUrl && (
                            <StudioAccordion title="Erase logo parts">
                                <p className="text-xs text-fg-subtle mb-2">
                                    Brush over anything the extraction kept that shouldn&apos;t be
                                    there (a stray glyph, a ® mark, edge speckle) to make it
                                    transparent. Use the square brush for straight edges. Everything
                                    you don&apos;t paint is left exactly as shown.
                                </p>
                                <MaskBrushEditor
                                    imageUrl={logoTouchUpUrl}
                                    mask={logoEraseB64}
                                    onMaskChange={onLogoErase}
                                    title="Erase logo parts"
                                    modalSubtitle="logo · erase"
                                    help="Brush over anything that shouldn't be in the logo to make it transparent. The square brush is handy for straight edges. Everything you don't paint is kept exactly as shown."
                                    bgStyle={{
                                        backgroundImage:
                                            'repeating-conic-gradient(#3a3a4a 0% 25%, #2a2a38 0% 50%)',
                                        backgroundSize: '22px 22px',
                                    }}
                                />
                            </StudioAccordion>
                        )}

                        {/* ACCORDION: Bulk seasons (shows only) */}
                        {item.kind === 'show' && (
                            <StudioAccordion title="Bulk seasons">
                                <SeasonControls
                                    variant="bulk"
                                    seasonNumber={seasonNumber}
                                    setSeasonNumber={setSeasonNumber}
                                    bulkSeasons={bulkSeasons}
                                    setBulkSeasons={setBulkSeasons}
                                    onBulkSeasons={onBulkSeasons}
                                    bulkProgress={bulkProgress}
                                    busy={busy}
                                />
                            </StudioAccordion>
                        )}

                        {/* ACCORDION: Recently generated (moved from Builder level) */}
                        <StudioAccordion title="Recently generated">
                            <HistorySection toast={toast} />
                        </StudioAccordion>
                    </section>
                </div>
            )}
        </section>
    );
};
