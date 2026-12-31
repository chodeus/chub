import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import { cl2kMakerAPI } from '../../utils/api/cl2k_maker.js';
import { LoadingButton } from '../../components/ui/index.js';
import {
    sortWordmarkFirst,
    customSig,
    urlForPath,
    readFileAsDataURL,
    downloadBlob,
    savedToast,
} from './cl2kHelpers.js';
import {
    BACKDROP_SOURCES,
    SourceSelector,
    SaveTargets,
    StudioAccordion,
    StudioGroupLabel,
    AssetWorkflowHint,
    HistorySection,
} from './Cl2kPanelParts.jsx';
import { BrushMask, MaskBrushEditor } from './Cl2kMaskEditor.jsx';
import { UploadArtCard, Picker, useGdriveBrowse, GDrivePicker } from './Cl2kPickers.jsx';
import { LogoSelector } from './Cl2kLogoSelector.jsx';

export const LogoAssetPanel = ({
    item,
    artBySource,
    loadingArt,
    saveTargets,
    canErase,
    canDetect,
    toast,
}) => {
    const [logo, setLogo] = useState(null); // file_path
    const [customLogo, setCustomLogo] = useState(null); // { b64, url, name }
    const [logoSource, setLogoSource] = useState('tmdb');
    // Switching OFF Upload clears the custom logo (same rule as every picker).
    const onLogoSource = s => {
        setLogoSource(s);
        if (s !== 'upload') setCustomLogo(null);
    };
    const logos = useMemo(
        () => sortWordmarkFirst(artBySource[logoSource]?.logos || []),
        [artBySource, logoSource]
    );
    const [whiten, setWhiten] = useState(false);
    // Flat white: paint the logo a pure-white silhouette (no two-tone keylines) —
    // for already-stylised/outline logos the CL2K-white pass mangles.
    const [flatWhite, setFlatWhite] = useState(false);
    // 3D logo: keep extruded art's lit face, drop the extrusion. Wins over flat.
    const [logo3d, setLogo3d] = useState(false);
    // Invert logo: white -> transparent, black -> white (plate/sticker art).
    const [invert, setInvert] = useState(false);
    const [previewUrl, setPreviewUrl] = useState(null); // UN-flipped (brush base)
    const [previewing, setPreviewing] = useState(false);
    const [busy, setBusy] = useState(false);
    const hasLogo = !!(logo || customLogo);

    // The logo + colour mode a processed result belongs to. Strokes and the brush
    // base are both keyed to it, so a stale mask becomes a derived no-op instead
    // of needing a reset (same as the Builder). ONE literal: a new colour field
    // added to only one of the two keys would silently un-key the other.
    const colorKey = `${customSig(customLogo) || logo}|${whiten}|${flatWhite}|${logo3d}|${invert}`;
    const [flip, setFlip] = useState(null); // { key, b64 }
    const flipB64 = flip && flip.key === colorKey ? flip.b64 : null;
    const setFlipB64 = useCallback(b64 => setFlip(b64 ? { key: colorKey, b64 } : null), [colorKey]);
    // Eraser strokes are keyed to the LOGO only (erasing is geometric — it survives
    // colour-mode switches, unlike the colour-dependent B/W flip).
    const eraseKey = customSig(customLogo) || logo;
    const [erase, setErase] = useState(null); // { key, b64 }
    const eraseB64 = erase && erase.key === eraseKey ? erase.b64 : null;
    const setEraseB64 = useCallback(
        b64 => setErase(b64 ? { key: eraseKey, b64 } : null),
        [eraseKey]
    );
    // The B/W touch-up brush now lives in a StudioAccordion (its own open state),
    // so no separate showTouchUp toggle is needed. `edited` is the preview with the
    // flip + erase masks applied (what the box shows and Export files).
    const [edited, setEdited] = useState(null); // { forKey, url }

    const setCustomExclusive = useCallback(c => {
        setCustomLogo(c);
        if (c) setLogo(null);
    }, []);

    // ─── Extract a logo from a poster (no AI) ──────────────────────────────────
    // Brush over a title on a poster; the key lifts it into a transparent logo,
    // which becomes the custom logo and flows through the same whiten/save. White
    // mode keys a white title by brightness; coloured mode keys by colour and
    // also carries the white words of a mixed title. Erase mode keys nothing by
    // appearance — it inpaints the title away and takes whatever changed — so it
    // needs an AI provider, and it is the only one that survives a title sitting
    // on busy art the other two can't separate it from.
    const [extractOpen, setExtractOpen] = useState(false);
    const [posterSource, setPosterSource] = useState('tmdb');
    const [posterPath, setPosterPath] = useState(null);
    const [customPoster, setCustomPoster] = useState(null); // { b64, url, name }
    const [extractMask, setExtractMask] = useState(null);
    const [extractMode, setExtractMode] = useState('white'); // white|subject|erase
    const [extracting, setExtracting] = useState(false);
    // Config can change under a mounted panel, so never submit a mode the button
    // has stopped offering.
    const activeExtractMode = extractMode === 'erase' && !canErase ? 'white' : extractMode;
    const posters = artBySource[posterSource]?.posters || [];
    const posterUrl = customPoster?.url || (posterPath ? urlForPath(posterPath) : null);
    // 'upload' AND 'gdrive' both seed customPoster, so only clear it when
    // switching to a picker source (same rule as the Poster tab's backdrop).
    const onPosterSource = s => {
        setPosterSource(s);
        if (s !== 'upload' && s !== 'gdrive') setCustomPoster(null);
    };
    const pickPoster = p => {
        setPosterPath(p);
        setCustomPoster(null);
        setExtractMask(null);
    };
    const onPosterFile = async e => {
        const f = e.target.files?.[0];
        e.target.value = '';
        if (!f) return;
        try {
            const url = await readFileAsDataURL(f);
            setCustomPoster({ b64: url.split(',').pop(), url, name: f.name });
            setPosterPath(null);
            setExtractMask(null);
        } catch (err) {
            toast.error(err.message || 'Could not read that image');
        }
    };
    // Synced GDrive posters matching the title (mirrors the Poster tab's backdrop
    // grab; grabbing a finished community poster here is the point: extract ITS
    // logo). A grab lands as the custom poster, so the brush/extract flow
    // downstream is identical to an upload.
    const gdriveQuery = (item.title ?? '').trim();
    const onGdriveGrab = useCallback(grabbed => {
        setCustomPoster(grabbed);
        setPosterPath(null);
        setExtractMask(null);
    }, []);
    const posterGdrive = useGdriveBrowse({
        kind: 'poster',
        active: posterSource === 'gdrive',
        query: gdriveQuery,
        onImport: onGdriveGrab,
    });
    // Detect/Tighten for the extract brush — the same endpoints as the AI
    // text-removal panel, sourced from the picked/uploaded poster. Detect
    // prefills EVERY text region (brush off credits/taglines before
    // extracting); tighten shrinks the brush to the glyph strokes, which also
    // confines the extraction keys to the title.
    const runPosterDetect = useCallback(async () => {
        if (!posterUrl) return null;
        try {
            const source = customPoster?.b64
                ? { image_b64: customPoster.b64 }
                : { image_path: posterPath };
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
    }, [posterUrl, posterPath, customPoster, toast]);
    const runPosterTighten = useCallback(
        async maskDataUrl => {
            if (!posterUrl || !maskDataUrl) return null;
            try {
                const source = customPoster?.b64
                    ? { image_b64: customPoster.b64 }
                    : { image_path: posterPath };
                const resp = await cl2kMakerAPI.tightenMask({ ...source, mask_b64: maskDataUrl });
                if (!resp?.data?.tightened) {
                    toast.info(resp?.data?.reason || 'Couldn’t isolate letters — kept your mask');
                    return null;
                }
                toast.success('Tightened to the letters — check the mask before extracting');
                return resp?.data?.mask || null;
            } catch (err) {
                toast.error(err.message || 'Tighten failed');
                return null;
            }
        },
        [posterUrl, posterPath, customPoster, toast]
    );
    const onExtract = async () => {
        if (!posterUrl) return;
        setExtracting(true);
        try {
            const blob = await cl2kMakerAPI.extractLogo({
                image_path: customPoster ? null : posterPath,
                image_b64: customPoster?.b64 || null,
                mask_b64: extractMask,
                mode: activeExtractMode,
            });
            const url = await readFileAsDataURL(blob);
            setCustomExclusive({ b64: url.split(',').pop(), url, name: 'extracted-logo.png' });
            setExtractOpen(false);
        } catch (err) {
            toast.error(err.message || 'Extraction failed');
        } finally {
            setExtracting(false);
        }
    };

    const req = useMemo(
        () => ({
            kind: item.kind,
            title: item.title,
            tmdb_id: item.tmdb_id,
            year: item.year,
            tvdb_id: item.tvdb_id,
            imdb_id: item.imdb_id,
            logo_path: customLogo ? null : logo,
            logo_b64: customLogo?.b64 || null,
            whiten,
            flat_white: flatWhite,
            logo_3d: logo3d,
            invert,
            flip_b64: flipB64,
            erase_b64: eraseB64,
            save_local: saveTargets.saveLocal,
            upload_gdrive: saveTargets.uploadGdrive,
        }),
        [
            item,
            logo,
            customLogo,
            whiten,
            flatWhite,
            logo3d,
            invert,
            flipB64,
            eraseB64,
            saveTargets.saveLocal,
            saveTargets.uploadGdrive,
        ]
    );
    const reqRef = useRef(req);
    useEffect(() => {
        reqRef.current = req;
    }, [req]);

    // Brush base: the processed logo WITHOUT any mask — it must stay stable as
    // strokes land, or the accumulated mask would be drawn over a moving target.
    // Both the touch-up and eraser brushes draw over this.
    useEffect(() => {
        if (!hasLogo) return undefined;
        let cancelled = false;
        // Abort in cleanup like the square/background previews: a rapid colour-mode
        // change would otherwise leave the superseded render running server-side.
        const aborter = new AbortController();
        const t = setTimeout(async () => {
            setPreviewing(true);
            try {
                const blob = await cl2kMakerAPI.logoAssetPreview(
                    {
                        ...reqRef.current,
                        flip_b64: null,
                        erase_b64: null,
                    },
                    { signal: aborter.signal }
                );
                if (!cancelled)
                    setPreviewUrl(prev => {
                        if (prev) URL.revokeObjectURL(prev);
                        return URL.createObjectURL(blob);
                    });
            } catch {
                /* quiet */
            } finally {
                if (!cancelled) setPreviewing(false);
            }
        }, 300);
        return () => {
            cancelled = true;
            aborter.abort();
            clearTimeout(t);
        };
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [colorKey]);
    useEffect(
        () => () => {
            if (previewUrl) URL.revokeObjectURL(previewUrl);
        },
        [previewUrl]
    );
    // Edited variant (flip + erase masks applied) for the preview box and Export.
    const editKey = `${colorKey}|${flipB64 || ''}|${eraseB64 || ''}`;
    const hasEdit = !!(flipB64 || eraseB64);
    useEffect(() => {
        if (!hasEdit) return undefined;
        let cancelled = false;
        const aborter = new AbortController();
        (async () => {
            try {
                const blob = await cl2kMakerAPI.logoAssetPreview(reqRef.current, {
                    signal: aborter.signal,
                });
                if (!cancelled)
                    setEdited(prev => {
                        if (prev?.url) URL.revokeObjectURL(prev.url);
                        return { forKey: editKey, url: URL.createObjectURL(blob) };
                    });
            } catch {
                /* quiet — the base preview still shows */
            }
        })();
        return () => {
            cancelled = true;
            aborter.abort();
        };
    }, [editKey, hasEdit]);
    useEffect(
        () => () => {
            if (edited?.url) URL.revokeObjectURL(edited.url);
        },
        [edited]
    );
    const displayUrl = hasEdit && edited?.forKey === editKey ? edited.url : previewUrl;

    const onExport = async () => {
        setBusy(true);
        try {
            const resp = await cl2kMakerAPI.logoAssetGenerate(req);
            savedToast(toast, resp?.data, 'Logo filed');
        } catch (err) {
            toast.error(err.message || 'Export failed');
        } finally {
            setBusy(false);
        }
    };

    // Download the processed logo (whiten/invert/flip applied) straight to the PC.
    const onDownload = async () => {
        setBusy(true);
        try {
            const blob = await cl2kMakerAPI.logoAssetPreview(req);
            downloadBlob(blob, `${item.title}${item.year ? ` (${item.year})` : ''} - logo.png`);
        } catch (err) {
            toast.error(err.message || 'Download failed');
        } finally {
            setBusy(false);
        }
    };

    const seg = on =>
        `px-3 py-1 text-sm rounded-md border ${
            on
                ? 'bg-primary text-on-color border-primary'
                : 'bg-surface text-fg-muted border-border hover:border-primary'
        }`;

    return (
        <section className="mt-4 grid grid-cols-1 xl:grid-cols-[320px_minmax(0,1fr)_300px] gap-4 items-start">
            {/* LEFT: logo source picker */}
            <div className="bg-surface border border-border rounded-lg p-4 flex flex-col gap-[18px]">
                <LogoSelector
                    variant="picker"
                    label="Logo"
                    logos={logos}
                    loading={loadingArt}
                    selected={logo}
                    onSelect={setLogo}
                    customLogo={customLogo}
                    onCustomChange={setCustomExclusive}
                    source={logoSource}
                    onSource={onLogoSource}
                    emptyText={
                        logoSource === 'plex' && artBySource.plex?.reason && !logos.length
                            ? artBySource.plex.reason
                            : 'No logos from this source — switch source or Upload a custom PNG.'
                    }
                />
            </div>

            {/* CENTER: sticky checkerboard preview + output */}
            <section className="xl:sticky xl:top-0 self-start flex flex-col items-center gap-[13px]">
                <div
                    className="relative w-full max-w-[480px] aspect-video rounded-[10px] overflow-hidden flex items-center justify-center border border-border shadow-lg"
                    style={{
                        backgroundImage: 'repeating-conic-gradient(#3a3a4a 0% 25%, #2a2a38 0% 50%)',
                        backgroundSize: '22px 22px',
                    }}
                >
                    {hasLogo && displayUrl ? (
                        <img
                            src={displayUrl}
                            alt="Logo preview"
                            className="max-w-[90%] max-h-[90%] object-contain"
                        />
                    ) : (
                        <span className="text-xs text-fg-subtle px-4 text-center bg-black/40 rounded px-2 py-1">
                            {hasLogo ? 'Rendering preview…' : 'Pick or upload a logo.'}
                        </span>
                    )}
                </div>
                <div className="w-full max-w-[480px] flex flex-col gap-2">
                    <p className="text-xs text-fg-subtle">
                        Filed as{' '}
                        <span className="text-fg-muted">Title (Year) {'{ids}'} - logo.png</span> and
                        applied to Plex/Kometa via Asset Renamerr — separate from any square art.
                    </p>
                    <AssetWorkflowHint />
                    <SaveTargets targets={saveTargets} />
                    <LoadingButton
                        onClick={onExport}
                        loading={busy || previewing}
                        disabled={!hasLogo || saveTargets.noTarget}
                        icon="save"
                    >
                        Export &amp; save logo
                    </LoadingButton>
                    <button
                        type="button"
                        onClick={onDownload}
                        disabled={!hasLogo || busy || previewing}
                        className="px-3 py-1.5 text-sm rounded-md border bg-surface text-fg-muted border-border hover:border-primary disabled:opacity-50"
                    >
                        Download to PC
                    </button>
                </div>
            </section>

            {/* RIGHT: colour controls + extract / touch-up / history accordions */}
            <section className="bg-surface border border-border rounded-lg p-4 flex flex-col gap-3.5">
                <div className="flex flex-col gap-3">
                    <StudioGroupLabel>Colour</StudioGroupLabel>
                    <div className="flex items-center gap-2">
                        <button
                            type="button"
                            className={seg(!whiten && !flatWhite && !logo3d)}
                            onClick={() => {
                                setWhiten(false);
                                setFlatWhite(false);
                                setLogo3d(false);
                                setInvert(false); // hidden outside CL2K white
                            }}
                        >
                            Original
                        </button>
                        <button
                            type="button"
                            className={seg(whiten && !flatWhite && !logo3d)}
                            onClick={() => {
                                setWhiten(true);
                                setFlatWhite(false);
                                setLogo3d(false);
                            }}
                        >
                            CL2K white
                        </button>
                        <button
                            type="button"
                            className={seg(flatWhite && !logo3d)}
                            onClick={() => {
                                setFlatWhite(true);
                                setWhiten(false);
                                setLogo3d(false);
                                setInvert(false);
                            }}
                        >
                            Flat white
                        </button>
                        <button
                            type="button"
                            className={seg(logo3d)}
                            onClick={() => {
                                setLogo3d(true);
                                setFlatWhite(false);
                                setWhiten(false);
                                setInvert(false);
                            }}
                        >
                            3D
                        </button>
                    </div>
                    <p className="text-xs text-fg-subtle">
                        Original keeps the clear logo&apos;s colours (the usual Plex/Kometa logo
                        asset). CL2K white recolours it to the CL2K two-tone — white fills, black
                        keylines — like a CL2K poster logo. Flat white paints the whole logo pure
                        white (no keylines) — best for outline or already-stylised logos the
                        two-tone pass mangles. 3D keeps only the lit letter faces of extruded /
                        bevelled art and drops the extrusion and shadow.
                    </p>
                    {whiten && !flatWhite && !logo3d && (
                        <label className="flex items-center gap-2 text-xs text-fg-muted cursor-pointer">
                            <input
                                type="checkbox"
                                checked={invert}
                                onChange={e => setInvert(e.target.checked)}
                            />
                            Invert logo
                            <span className="text-fg-subtle">
                                — white becomes transparent, black becomes white (for plate/sticker
                                logos)
                            </span>
                        </label>
                    )}
                </div>

                {/* ACCORDION: Extract logo from poster (controlled — onExtract
                    collapses it on success via setExtractOpen). */}
                <StudioAccordion
                    title="Extract logo from poster"
                    open={extractOpen}
                    onToggle={() => setExtractOpen(o => !o)}
                >
                    <div className="flex flex-col gap-3">
                        <p className="text-xs text-fg-subtle">
                            Pull a title straight off a poster. White and Coloured key it locally,
                            with no AI; Busy art runs your configured eraser (LaMa sidecar or
                            OpenAI) first. Pick a poster, brush over the title (a loose scribble is
                            fine; keep off bright areas), then Extract. Detect text prefills every
                            text region on the poster — brush off the bits you don&apos;t want;
                            Tighten to letters shrinks your brush to the glyphs for a cleaner key.
                            The result becomes your logo below.
                        </p>
                        {posterSource === 'upload' ? (
                            <UploadArtCard
                                label="Poster"
                                headerRight={
                                    <SourceSelector
                                        value={posterSource}
                                        onChange={onPosterSource}
                                        sources={BACKDROP_SOURCES}
                                    />
                                }
                                custom={customPoster}
                                onFile={onPosterFile}
                                onClear={() => setCustomPoster(null)}
                            />
                        ) : posterSource === 'gdrive' ? (
                            <GDrivePicker
                                kind="poster"
                                gdrive={posterGdrive}
                                label="Poster"
                                headerRight={
                                    <SourceSelector
                                        value={posterSource}
                                        onChange={onPosterSource}
                                        sources={BACKDROP_SOURCES}
                                    />
                                }
                                custom={customPoster}
                                onClear={() => setCustomPoster(null)}
                            />
                        ) : (
                            <Picker
                                label="Poster"
                                headerRight={
                                    <SourceSelector
                                        value={posterSource}
                                        onChange={onPosterSource}
                                        sources={BACKDROP_SOURCES}
                                    />
                                }
                                items={posters}
                                loading={loadingArt}
                                selected={posterPath}
                                onSelect={pickPoster}
                                aspect="aspect-[2/3]"
                                emptyText={
                                    posterSource === 'plex' &&
                                    artBySource.plex?.reason &&
                                    !posters.length
                                        ? artBySource.plex.reason
                                        : 'No posters from this source — switch source or Upload one.'
                                }
                            />
                        )}
                        {posterUrl && (
                            <div>
                                <div className="flex items-center gap-2 mb-1">
                                    <button
                                        type="button"
                                        className={seg(activeExtractMode === 'white')}
                                        onClick={() => setExtractMode('white')}
                                    >
                                        White title
                                    </button>
                                    <button
                                        type="button"
                                        className={seg(activeExtractMode === 'subject')}
                                        onClick={() => setExtractMode('subject')}
                                    >
                                        Coloured / mixed title
                                    </button>
                                    {canErase && (
                                        <button
                                            type="button"
                                            className={seg(activeExtractMode === 'erase')}
                                            onClick={() => setExtractMode('erase')}
                                        >
                                            Busy art (AI erase)
                                        </button>
                                    )}
                                </div>
                                <p className="text-xs text-fg-subtle mb-1">
                                    {activeExtractMode === 'erase'
                                        ? 'Brush over the title, then Tighten — the AI erases it and keeps whatever changed. Slower, but it holds up where the colour keys chew the letters:'
                                        : activeExtractMode === 'subject'
                                          ? 'Brush over the whole title — mixed white + coloured titles are keyed together:'
                                          : 'Brush over the white title:'}
                                </p>
                                <div className="bg-black rounded p-1 inline-block max-w-full">
                                    <BrushMask
                                        imageUrl={posterUrl}
                                        brushSize={18}
                                        onMaskChange={setExtractMask}
                                        initialMask={extractMask}
                                        onDetectText={canDetect ? runPosterDetect : null}
                                        onTightenText={runPosterTighten}
                                    />
                                </div>
                            </div>
                        )}
                        <LoadingButton
                            onClick={onExtract}
                            loading={extracting}
                            disabled={!posterUrl || !extractMask}
                            icon="content_cut"
                        >
                            Extract logo
                        </LoadingButton>
                    </div>
                </StudioAccordion>

                {/* ACCORDION: Logo touch-up (B/W brush over the processed logo) */}
                {whiten && hasLogo && previewUrl && (
                    <StudioAccordion title="Logo touch-up">
                        <p className="text-xs text-fg-subtle mb-2">
                            <span className="text-fg-muted">
                                Most logos whiten correctly — you can skip this.
                            </span>{' '}
                            Only if a part came out the wrong shade, brush over just those spots to
                            flip them black↔white. Everything you don&apos;t paint is left exactly
                            as shown.
                        </p>
                        <div className="bg-black rounded p-1 inline-block max-w-full">
                            <BrushMask
                                imageUrl={previewUrl}
                                brushSize={10}
                                onMaskChange={setFlipB64}
                                initialMask={flipB64}
                            />
                        </div>
                    </StudioAccordion>
                )}

                {/* ACCORDION: Eraser (brush parts of the logo to transparent) */}
                {hasLogo && previewUrl && (
                    <StudioAccordion title="Erase logo parts">
                        <p className="text-xs text-fg-subtle mb-2">
                            Brush over anything the extraction kept that shouldn&apos;t be there (a
                            stray glyph, a ® mark, edge speckle) to make it transparent. Use the
                            square brush for straight edges. Everything you don&apos;t paint is left
                            exactly as shown; applies to the preview and the saved logo.
                        </p>
                        <MaskBrushEditor
                            imageUrl={previewUrl}
                            mask={eraseB64}
                            onMaskChange={setEraseB64}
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

                {/* ACCORDION: Recently generated */}
                <StudioAccordion title="Recently generated">
                    <HistorySection toast={toast} />
                </StudioAccordion>
            </section>
        </section>
    );
};
