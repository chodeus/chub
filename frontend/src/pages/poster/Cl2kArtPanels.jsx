import React, { useEffect, useMemo, useRef, useState } from 'react';

import { cl2kMakerAPI } from '../../utils/api/cl2k_maker.js';
import { LoadingButton } from '../../components/ui/index.js';
import { customSig, urlForPath, readFileAsDataURL, savedToast } from './cl2kHelpers.js';
import {
    SourceSelector,
    PreviewRefreshing,
    SaveTargets,
    StudioAccordion,
    StudioGroupLabel,
    AssetWorkflowHint,
    HistorySection,
} from './Cl2kPanelParts.jsx';
import { FramingSliders, useAssetFraming, SquareFramer } from './Cl2kFraming.jsx';
import { UploadArtCard, Picker } from './Cl2kPickers.jsx';

// Season selector for the asset makers: file the art for ONE season of a show
// (` - Season NN` naming; Plex seasons take background/square art and Kometa
// reads Season##_background). Blank = the show itself. Hidden for movies and
// collections (no seasons to target).
const AssetSeasonField = ({ show, value, onChange }) => {
    if (!show) return null;
    return (
        <label className="flex items-center gap-2 text-sm text-fg-muted">
            <span className="w-28">Season</span>
            <input
                type="number"
                min="0"
                max="99"
                value={value}
                onChange={e => onChange(e.target.value)}
                placeholder="blank = the show itself"
                className="flex-1 bg-surface border border-border rounded px-2 py-1 text-sm text-fg"
            />
        </label>
    );
};

const seasonSuffix = seasonNum =>
    seasonNum === null
        ? ''
        : seasonNum === 0
          ? ' - Specials'
          : ` - Season ${String(seasonNum).padStart(2, '0')}`;

export const SquareArtPanel = ({ item, artBySource, loadingArt, saveTargets, toast }) => {
    const [backdrop, setBackdrop] = useState(null); // file_path | url
    const [customBg, setCustomBg] = useState(null); // { b64, url, name }
    const [bgSource, setBgSource] = useState('tmdb');
    const backdrops = artBySource[bgSource]?.backdrops || [];
    const posters = artBySource[bgSource]?.posters || [];
    // Leaving the Upload source clears the custom image so a provider pick wins.
    const onBgSource = s => {
        setBgSource(s);
        if (s !== 'upload') {
            setCustomBg(null);
            onSrcRatio(null);
        }
    };
    const pickBackdrop = p => {
        setBackdrop(p);
        setCustomBg(null);
        onSrcRatio(null); // the old ratio must not outlive the old image
    };
    const [focusX, setFocusX] = useState(0.5);
    const {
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
    } = useAssetFraming(1);
    const [seasonNumber, setSeasonNumber] = useState(''); // '' = show-level asset
    const [previewUrl, setPreviewUrl] = useState(null);
    const [previewing, setPreviewing] = useState(false);
    const [busy, setBusy] = useState(false);

    const srcUrl = customBg?.url || (backdrop ? urlForPath(backdrop) : null);
    const hasSrc = !!(customBg || backdrop);
    const seasonNum = item.kind === 'show' && seasonNumber !== '' ? Number(seasonNumber) : null;

    const req = useMemo(
        () => ({
            kind: item.kind,
            title: item.title,
            tmdb_id: item.tmdb_id,
            year: item.year,
            tvdb_id: item.tvdb_id,
            imdb_id: item.imdb_id,
            season_number: seasonNum,
            backdrop_path: customBg ? null : backdrop,
            backdrop_b64: customBg?.b64 || null,
            focus_x: focusX,
            fit_mode: fitMode,
            v_pos: vPos,
            zoom,
            mirror,
            save_local: saveTargets.saveLocal,
            upload_gdrive: saveTargets.uploadGdrive,
        }),
        [
            item,
            backdrop,
            customBg,
            focusX,
            fitMode,
            vPos,
            zoom,
            mirror,
            seasonNum,
            saveTargets.saveLocal,
            saveTargets.uploadGdrive,
        ]
    );
    const reqRef = useRef(req);
    useEffect(() => {
        reqRef.current = req;
    }, [req]);

    const sig = `${customSig(customBg) || backdrop}|${focusX}|${vPos}|${fitMode}|${zoom}|${mirror}`;
    useEffect(() => {
        if (!hasSrc) return undefined;
        let cancelled = false;
        const aborter = new AbortController();
        const t = setTimeout(async () => {
            setPreviewing(true);
            try {
                const blob = await cl2kMakerAPI.squarePreview(reqRef.current, {
                    signal: aborter.signal,
                });
                if (!cancelled)
                    setPreviewUrl(prev => {
                        if (prev) URL.revokeObjectURL(prev);
                        return URL.createObjectURL(blob);
                    });
            } catch {
                /* quiet — the source may be unset mid-change */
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
    }, [sig]);
    useEffect(
        () => () => {
            if (previewUrl) URL.revokeObjectURL(previewUrl);
        },
        [previewUrl]
    );

    const onFile = async e => {
        const f = e.target.files?.[0];
        e.target.value = '';
        if (!f) return;
        try {
            const url = await readFileAsDataURL(f);
            setCustomBg({ b64: url.split(',').pop(), url, name: f.name });
            onSrcRatio(null);
            setBackdrop(null);
        } catch (err) {
            toast.error(err.message || 'Could not read that image');
        }
    };

    const onGenerate = async () => {
        setBusy(true);
        try {
            const resp = await cl2kMakerAPI.squareGenerate(req);
            savedToast(toast, resp?.data, 'Square art generated');
        } catch (err) {
            toast.error(err.message || 'Generate failed');
        } finally {
            setBusy(false);
        }
    };

    return (
        <section className="mt-4 grid grid-cols-1 xl:grid-cols-[320px_minmax(0,1fr)_300px] gap-4 items-start">
            {/* LEFT: source pickers */}
            <div className="bg-surface border border-border rounded-lg p-4 flex flex-col gap-[18px]">
                {bgSource === 'upload' ? (
                    <UploadArtCard
                        label="Source art (backdrop)"
                        headerRight={<SourceSelector value={bgSource} onChange={onBgSource} />}
                        custom={customBg}
                        onFile={onFile}
                        onClear={() => setCustomBg(null)}
                    />
                ) : (
                    <Picker
                        label="Source art (backdrop)"
                        headerRight={<SourceSelector value={bgSource} onChange={onBgSource} />}
                        items={backdrops}
                        loading={loadingArt}
                        selected={backdrop}
                        onSelect={pickBackdrop}
                        aspect="aspect-video"
                        emptyText={
                            bgSource === 'plex' &&
                            artBySource.plex?.reason &&
                            !backdrops.length &&
                            !posters.length
                                ? artBySource.plex.reason
                                : 'No backdrops from this source.'
                        }
                    />
                )}
                {/* Posters as a source too: pick a 2:3 poster and the framer below
                    crops it to fit (fill/fit + zoom/drag). Lets a larger poster
                    become square art or a 16:9 background. */}
                {bgSource !== 'upload' && posters.length > 0 && (
                    <Picker
                        label="Poster (crop to fit)"
                        items={posters}
                        loading={loadingArt}
                        selected={backdrop}
                        onSelect={pickBackdrop}
                        aspect="aspect-[2/3]"
                        emptyText="No posters from this source."
                    />
                )}
            </div>

            {/* CENTER: sticky preview + framer + output */}
            <section className="xl:sticky xl:top-0 self-start flex flex-col items-center gap-[13px]">
                <div className="relative w-full max-w-[420px] aspect-square bg-black rounded-[10px] overflow-hidden flex items-center justify-center border border-border shadow-lg">
                    {hasSrc && previewUrl ? (
                        <>
                            <img
                                src={previewUrl}
                                alt="Square art preview"
                                className="w-full h-full object-contain"
                            />
                            <PreviewRefreshing active={previewing} />
                        </>
                    ) : (
                        <span className="text-xs text-fg-subtle px-4 text-center">
                            {hasSrc ? 'Rendering preview…' : 'Pick or upload source art.'}
                        </span>
                    )}
                </div>

                {srcUrl && (
                    <div className="w-full max-w-[420px]">
                        <SquareFramer
                            imageUrl={srcUrl}
                            focusX={focusX}
                            vPos={vPos}
                            onChange={(fx, vp) => {
                                setFocusX(fx);
                                setVPos(vp);
                            }}
                            fitMode={fitMode}
                            setFitMode={setFitMode}
                            zoom={zoom}
                            setZoom={setZoom}
                            mirror={mirror}
                            setMirror={setMirror}
                            ratio={srcRatio}
                            onRatio={onSrcRatio}
                        />
                    </div>
                )}

                <div className="w-full max-w-[420px] flex flex-col gap-2">
                    <AssetSeasonField
                        show={item.kind === 'show'}
                        value={seasonNumber}
                        onChange={setSeasonNumber}
                    />
                    <p className="text-xs text-fg-subtle">
                        Saved as{' '}
                        <span className="text-fg-muted">
                            Title (Year) {'{ids}'}
                            {seasonSuffix(seasonNum)} - squareart.jpg
                        </span>{' '}
                        and applied to Plex via Asset Renamerr (square art is Plex-direct only).
                    </p>
                    <AssetWorkflowHint />
                    <SaveTargets targets={saveTargets} />
                    <LoadingButton
                        onClick={onGenerate}
                        loading={busy || previewing}
                        disabled={!hasSrc || saveTargets.noTarget}
                        icon="save"
                    >
                        Generate &amp; save
                    </LoadingButton>
                </div>
            </section>

            {/* RIGHT: framing + history accordion */}
            <section className="bg-surface border border-border rounded-lg p-4 flex flex-col gap-3.5">
                <div className="flex flex-col gap-3">
                    <StudioGroupLabel>Framing</StudioGroupLabel>
                    <FramingSliders
                        zoom={zoom}
                        setZoom={setZoom}
                        vPos={vPos}
                        setVPos={setVPos}
                        vPosLimits={vPosLimits}
                        frameLabel="1:1 square"
                    />
                </div>
                <StudioAccordion title="Recently generated">
                    <HistorySection toast={toast} />
                </StudioAccordion>
            </section>
        </section>
    );
};

export const BackgroundArtPanel = ({ item, artBySource, loadingArt, saveTargets, toast }) => {
    const [backdrop, setBackdrop] = useState(null); // file_path | url
    const [customBg, setCustomBg] = useState(null); // { b64, url, name }
    const [bgSource, setBgSource] = useState('tmdb');
    const backdrops = artBySource[bgSource]?.backdrops || [];
    const posters = artBySource[bgSource]?.posters || [];
    const onBgSource = s => {
        setBgSource(s);
        if (s !== 'upload') {
            setCustomBg(null);
            onSrcRatio(null);
        }
    };
    const pickBackdrop = p => {
        setBackdrop(p);
        setCustomBg(null);
        onSrcRatio(null); // the old ratio must not outlive the old image
    };
    const [focusX, setFocusX] = useState(0.5);
    const {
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
    } = useAssetFraming(9 / 16);
    const [resolution, setResolution] = useState('1080p'); // 1080p | 4k (Plex dims)
    const [seasonNumber, setSeasonNumber] = useState(''); // '' = show-level asset
    const [previewUrl, setPreviewUrl] = useState(null);
    const [previewing, setPreviewing] = useState(false);
    const [busy, setBusy] = useState(false);

    const srcUrl = customBg?.url || (backdrop ? urlForPath(backdrop) : null);
    const hasSrc = !!(customBg || backdrop);
    const seasonNum = item.kind === 'show' && seasonNumber !== '' ? Number(seasonNumber) : null;

    const req = useMemo(
        () => ({
            kind: item.kind,
            title: item.title,
            tmdb_id: item.tmdb_id,
            year: item.year,
            tvdb_id: item.tvdb_id,
            imdb_id: item.imdb_id,
            season_number: seasonNum,
            backdrop_path: customBg ? null : backdrop,
            backdrop_b64: customBg?.b64 || null,
            focus_x: focusX,
            fit_mode: fitMode,
            v_pos: vPos,
            zoom,
            mirror,
            resolution,
            save_local: saveTargets.saveLocal,
            upload_gdrive: saveTargets.uploadGdrive,
        }),
        [
            item,
            backdrop,
            customBg,
            focusX,
            fitMode,
            vPos,
            zoom,
            mirror,
            resolution,
            seasonNum,
            saveTargets.saveLocal,
            saveTargets.uploadGdrive,
        ]
    );
    const reqRef = useRef(req);
    useEffect(() => {
        reqRef.current = req;
    }, [req]);

    // Preview renders at 1080p regardless of resolution — same 16:9 frame.
    const sig = `${customSig(customBg) || backdrop}|${focusX}|${vPos}|${fitMode}|${zoom}|${mirror}`;
    useEffect(() => {
        if (!hasSrc) return undefined;
        let cancelled = false;
        const aborter = new AbortController();
        const t = setTimeout(async () => {
            setPreviewing(true);
            try {
                const blob = await cl2kMakerAPI.backgroundPreview(reqRef.current, {
                    signal: aborter.signal,
                });
                if (!cancelled)
                    setPreviewUrl(prev => {
                        if (prev) URL.revokeObjectURL(prev);
                        return URL.createObjectURL(blob);
                    });
            } catch {
                /* quiet — the source may be unset mid-change */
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
    }, [sig]);
    useEffect(
        () => () => {
            if (previewUrl) URL.revokeObjectURL(previewUrl);
        },
        [previewUrl]
    );

    const onFile = async e => {
        const f = e.target.files?.[0];
        e.target.value = '';
        if (!f) return;
        try {
            const url = await readFileAsDataURL(f);
            setCustomBg({ b64: url.split(',').pop(), url, name: f.name });
            onSrcRatio(null);
            setBackdrop(null);
        } catch (err) {
            toast.error(err.message || 'Could not read that image');
        }
    };

    const onGenerate = async () => {
        setBusy(true);
        try {
            const resp = await cl2kMakerAPI.backgroundGenerate(req);
            savedToast(toast, resp?.data, 'Background art generated');
        } catch (err) {
            toast.error(err.message || 'Generate failed');
        } finally {
            setBusy(false);
        }
    };

    return (
        <section className="mt-4 grid grid-cols-1 xl:grid-cols-[320px_minmax(0,1fr)_300px] gap-4 items-start">
            {/* LEFT: source pickers */}
            <div className="bg-surface border border-border rounded-lg p-4 flex flex-col gap-[18px]">
                {bgSource === 'upload' ? (
                    <UploadArtCard
                        label="Source art (backdrop)"
                        headerRight={<SourceSelector value={bgSource} onChange={onBgSource} />}
                        custom={customBg}
                        onFile={onFile}
                        onClear={() => setCustomBg(null)}
                    />
                ) : (
                    <Picker
                        label="Source art (backdrop)"
                        headerRight={<SourceSelector value={bgSource} onChange={onBgSource} />}
                        items={backdrops}
                        loading={loadingArt}
                        selected={backdrop}
                        onSelect={pickBackdrop}
                        aspect="aspect-video"
                        emptyText={
                            bgSource === 'plex' &&
                            artBySource.plex?.reason &&
                            !backdrops.length &&
                            !posters.length
                                ? artBySource.plex.reason
                                : 'No backdrops from this source.'
                        }
                    />
                )}
                {/* Posters as a source too: pick a 2:3 poster and the framer below
                    crops it to fit (fill/fit + zoom/drag). Lets a larger poster
                    become square art or a 16:9 background. */}
                {bgSource !== 'upload' && posters.length > 0 && (
                    <Picker
                        label="Poster (crop to fit)"
                        items={posters}
                        loading={loadingArt}
                        selected={backdrop}
                        onSelect={pickBackdrop}
                        aspect="aspect-[2/3]"
                        emptyText="No posters from this source."
                    />
                )}
            </div>

            {/* CENTER: sticky preview + framer + output */}
            <section className="xl:sticky xl:top-0 self-start flex flex-col items-center gap-[13px]">
                <div className="relative w-full max-w-[560px] aspect-video bg-black rounded-[10px] overflow-hidden flex items-center justify-center border border-border shadow-lg">
                    {hasSrc && previewUrl ? (
                        <>
                            <img
                                src={previewUrl}
                                alt="Background art preview"
                                className="w-full h-full object-contain"
                            />
                            <PreviewRefreshing active={previewing} />
                        </>
                    ) : (
                        <span className="text-xs text-fg-subtle px-4 text-center">
                            {hasSrc ? 'Rendering preview…' : 'Pick or upload source art.'}
                        </span>
                    )}
                </div>

                {srcUrl && (
                    <div className="w-full max-w-[560px]">
                        <SquareFramer
                            imageUrl={srcUrl}
                            focusX={focusX}
                            vPos={vPos}
                            onChange={(fx, vp) => {
                                setFocusX(fx);
                                setVPos(vp);
                            }}
                            fitMode={fitMode}
                            setFitMode={setFitMode}
                            zoom={zoom}
                            setZoom={setZoom}
                            mirror={mirror}
                            setMirror={setMirror}
                            ratio={srcRatio}
                            onRatio={onSrcRatio}
                            aspect={9 / 16}
                            title="Crop to 16:9"
                            frameName="16:9 frame"
                        />
                    </div>
                )}

                <div className="w-full max-w-[560px] flex flex-col gap-2">
                    <AssetSeasonField
                        show={item.kind === 'show'}
                        value={seasonNumber}
                        onChange={setSeasonNumber}
                    />
                    <p className="text-xs text-fg-subtle">
                        Saved as{' '}
                        <span className="text-fg-muted">
                            Title (Year) {'{ids}'}
                            {seasonSuffix(seasonNum)} - background.jpg
                        </span>{' '}
                        and applied to Plex/Kometa via Asset Renamerr.
                    </p>
                    <AssetWorkflowHint />
                    <SaveTargets targets={saveTargets} />
                    <LoadingButton
                        onClick={onGenerate}
                        loading={busy || previewing}
                        disabled={!hasSrc || saveTargets.noTarget}
                        icon="save"
                    >
                        Generate &amp; save
                    </LoadingButton>
                </div>
            </section>

            {/* RIGHT: FRAMING (resolution) + history accordion */}
            <section className="bg-surface border border-border rounded-lg p-4 flex flex-col gap-3.5">
                <div className="flex flex-col gap-3">
                    <StudioGroupLabel>Framing</StudioGroupLabel>
                    <div className="flex items-center justify-between">
                        <span className="text-sm text-fg-muted">
                            Resolution{' '}
                            <span className="font-mono text-xs text-fg-subtle">
                                {resolution === '4k' ? '3840×2160' : '1920×1080'}
                            </span>
                        </span>
                        <div className="flex gap-1 p-1 rounded-lg bg-surface-inset border border-border">
                            <button
                                type="button"
                                onClick={() => setResolution('1080p')}
                                className={`px-3 py-1.5 rounded-md font-mono text-xs ${
                                    resolution !== '4k'
                                        ? 'bg-primary text-on-color font-semibold'
                                        : 'text-fg-muted hover:text-fg'
                                }`}
                            >
                                1080p
                            </button>
                            <button
                                type="button"
                                onClick={() => setResolution('4k')}
                                className={`px-3 py-1.5 rounded-md font-mono text-xs ${
                                    resolution === '4k'
                                        ? 'bg-primary text-on-color font-semibold'
                                        : 'text-fg-muted hover:text-fg'
                                }`}
                            >
                                4K
                            </button>
                        </div>
                    </div>
                    <FramingSliders
                        zoom={zoom}
                        setZoom={setZoom}
                        vPos={vPos}
                        setVPos={setVPos}
                        vPosLimits={vPosLimits}
                        frameLabel="16:9 frame"
                    />
                </div>
                <StudioAccordion title="Recently generated">
                    <HistorySection toast={toast} />
                </StudioAccordion>
            </section>
        </section>
    );
};
