import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router';

import { cl2kMakerAPI } from '../../utils/api/cl2k_maker.js';
import { configAPI } from '../../utils/api/config.js';
import { posterSelfHealAPI } from '../../utils/api/posterSelfHeal.js';
import { useStreamToken } from '../../hooks/useStreamToken.js';
import { useToast } from '../../contexts/ToastContext.jsx';
import { PageHeader } from '../../components/ui/index.js';
import { SS_ITEM, SS_SELKEY, SS_BUILDER, ssRead, ssWrite, ssRemove } from './cl2kDraft.js';
import { normalizeKind } from './cl2kHelpers.js';
import { TitlePicker } from './Cl2kTitlePicker.jsx';
import { Builder } from './Cl2kBuilder.jsx';

// Small self-contained badge: shows "N posters need review" linking to the
// Poster Healer review page, only when the healer has open proposals. Lives here
// so the CL2K page surfaces healer work without threading state through the page.
const HealReviewLink = () => {
    const [count, setCount] = useState(0);
    useEffect(() => {
        posterSelfHealAPI
            .count()
            .then(r => setCount(r?.data?.count || 0))
            .catch(() => {});
    }, []);
    if (!count) return null;
    return (
        <Link to="/poster/heal-review" className="font-medium text-warning hover:underline">
            {count} poster{count === 1 ? '' : 's'} need review →
        </Link>
    );
};

/**
 * CL2K Poster Maker.
 *
 * A 4-stage flow that turns a TMDB/TVDB/IMDB title into a DAPS-named CL2K
 * poster:
 *   1. Pick title — TMDB search, ID/URL paste, or a deep link from Unmatched
 *      Assets (?tmdb_id=&type=&title=).
 *   2. Source — where the artwork comes from: TMDB, fanart.tv, a manually
 *      cleaned backdrop, a finished poster used as-is, or a Drive .psd.
 *   3. Build + preview — art/logo picker, optional AI text-removal driven by a
 *      brushed mask, and a live preview.
 *   4. Output — generate (write + cache), export a layered .psd, download the
 *      backdrop for an external clean-up handoff, or browse history.
 *
 * Non-visual knobs (logo width, whiten, language, AI provider, save locations)
 * live in Module Settings → CL2K Maker; this page reads them and links back to
 * edit. Saves route by artwork type: every configured local folder / Drive that
 * claims the type gets a copy; nothing routed = downloadable only.
 */

const Cl2kMakerPage = () => {
    // Keep every proxied Plex-art <img>/fetch URL fresh as the stream token rotates.
    useStreamToken();
    const toast = useToast();
    const [searchParams] = useSearchParams();

    const [config, setConfig] = useState(null);
    // Drive-upload status (enabled + has a usable OAuth token) for the banner warning.
    const [uploadStatus, setUploadStatus] = useState(null);

    // Selected item: { tmdb_id, kind, title, year, tvdb_id, imdb_id } | null.
    // Seeded from an Unmatched-Assets deep link
    // (?tmdb_id=&type=&title=&year=&tvdb_id=&imdb_id=) when present; otherwise
    // restored from sessionStorage so an in-progress poster survives navigation.
    const [item, setItem] = useState(() => {
        const tmdbId = searchParams.get('tmdb_id');
        const tvdbId = searchParams.get('tvdb_id');
        const imdbId = searchParams.get('imdb_id');
        // A deep link carries any of tmdb/tvdb/imdb. A TVDB/IMDB-only link — e.g.
        // an unmatched Sonarr show TMDB has no cross-link for — seeds with a null
        // tmdb_id; the resolve-on-entry effect below fills it when a match exists.
        if (tmdbId || tvdbId || imdbId) {
            // A fresh deep link is a new title — drop any stale builder snapshot.
            ssRemove(SS_BUILDER);
            return {
                tmdb_id: tmdbId ? Number(tmdbId) : null,
                kind: normalizeKind(searchParams.get('type')),
                title: searchParams.get('title') || '',
                year: searchParams.get('year') ? Number(searchParams.get('year')) : null,
                tvdb_id: tvdbId ? Number(tvdbId) : null,
                imdb_id: imdbId || null,
            };
        }
        return ssRead(SS_ITEM, null);
    });

    // Bumped only when a NEW title is picked, so editing the ids in-place doesn't
    // remount the Builder (which would wipe panel state). Restored too, so the
    // Builder remounts with the same key and re-reads its saved selections.
    const [selectionKey, setSelectionKey] = useState(() => ssRead(SS_SELKEY, 0));
    const pickItem = useCallback(it => {
        ssRemove(SS_BUILDER); // a new title starts the builder fresh
        setItem(it);
        setSelectionKey(k => k + 1);
    }, []);

    // Persist the selected title + selection key across navigation.
    useEffect(() => {
        ssWrite(SS_ITEM, item);
    }, [item]);
    useEffect(() => {
        ssWrite(SS_SELKEY, selectionKey);
    }, [selectionKey]);

    const resetItem = useCallback(() => {
        ssRemove(SS_ITEM);
        ssRemove(SS_BUILDER);
        setItem(null);
    }, []);

    // Resolve a blank title from whatever id the item carries (TMDB → TVDB → IMDB)
    // so an id-only entry (paste / Edit IDs / deep link) shows the real name in the
    // header instead of "TMDB #…". Runs once per id-set and never overrides a title
    // the user has typed; a miss is harmless (the backend still backfills the
    // filename at save time).
    const titleProbe = useRef(null);
    // A newly picked title resets the probe so re-entering the same id resolves again.
    useEffect(() => {
        titleProbe.current = null;
    }, [selectionKey]);
    useEffect(() => {
        if (!item || item.kind === 'collection' || (item.title || '').trim()) return undefined;
        const sig = `${item.tmdb_id || ''}|${item.tvdb_id || ''}|${item.imdb_id || ''}`;
        if (sig === '||' || titleProbe.current === sig) return undefined;
        titleProbe.current = sig;
        let cancelled = false;
        (async () => {
            try {
                const resp = await cl2kMakerAPI.details(item.tmdb_id, item.kind, {
                    tvdbId: item.tvdb_id,
                    imdbId: item.imdb_id,
                });
                const title = resp?.data?.title;
                if (!cancelled && title) {
                    setItem(prev =>
                        prev && !(prev.title || '').trim()
                            ? { ...prev, title, year: prev.year ?? resp.data.year ?? null }
                            : prev
                    );
                }
            } catch {
                /* leave blank — the backend still backfills the filename on save */
            }
        })();
        return () => {
            cancelled = true;
        };
    }, [item]);

    // A TVDB/IMDB-only entry (deep link, or a paste TMDB has no cross-link for)
    // carries no tmdb_id, so the TMDB art picker comes back empty. Resolve one in
    // the background and patch it in when TMDB has the link — unlocking the full
    // TMDB/fanart picker. A miss is harmless (Plex art + Edit IDs still work).
    // Runs once per id-set and never clobbers an existing tmdb_id.
    const idResolveProbe = useRef(null);
    useEffect(() => {
        idResolveProbe.current = null;
    }, [selectionKey]);
    useEffect(() => {
        if (!item || item.tmdb_id || item.kind === 'collection') return undefined;
        const ext = item.tvdb_id
            ? { id: item.tvdb_id, source: 'tvdb_id' }
            : item.imdb_id
              ? { id: item.imdb_id, source: 'imdb_id' }
              : null;
        if (!ext) return undefined;
        const sig = `${ext.source}:${ext.id}`;
        if (idResolveProbe.current === sig) return undefined;
        idResolveProbe.current = sig;
        let cancelled = false;
        (async () => {
            try {
                const resp = await cl2kMakerAPI.resolve(String(ext.id), ext.source, item.kind);
                const tmdbId = resp?.data?.tmdb_id;
                if (!cancelled && tmdbId) {
                    setItem(prev =>
                        prev && !prev.tmdb_id ? { ...prev, tmdb_id: Number(tmdbId) } : prev
                    );
                }
            } catch {
                /* leave tmdb_id null — Plex/fanart by tvdb + Edit IDs still work */
            }
        })();
        return () => {
            cancelled = true;
        };
    }, [item]);

    useEffect(() => {
        let cancelled = false;
        (async () => {
            try {
                const [cfgResp, statusResp] = await Promise.allSettled([
                    configAPI.fetchConfig({ useCache: false }),
                    cl2kMakerAPI.uploadStatus(),
                ]);
                if (cancelled) return;
                setConfig(
                    cfgResp.status === 'fulfilled' ? cfgResp.value?.data?.cl2k_maker || {} : {}
                );
                if (statusResp.status === 'fulfilled') {
                    setUploadStatus(statusResp.value?.data || null);
                }
            } catch {
                if (!cancelled) setConfig({});
            }
        })();
        return () => {
            cancelled = true;
        };
    }, []);

    return (
        <div className="cl2k-page p-4 md:p-6 pb-24">
            {/* Brand-styled range sliders (mock spec) — scoped to this page so
                it stays ':full'-image and doesn't touch shared CSS. */}
            <style>{`
.cl2k-page input[type=range]{-webkit-appearance:none;appearance:none;height:5px;border-radius:3px;background:#2a3052;accent-color:var(--primary);cursor:pointer;}
.cl2k-page input[type=range]::-webkit-slider-thumb{-webkit-appearance:none;width:15px;height:15px;border-radius:50%;background:#fff;box-shadow:0 1px 4px rgba(0,0,0,.5);cursor:pointer;}
.cl2k-page input[type=range]::-moz-range-thumb{width:15px;height:15px;border:none;border-radius:50%;background:#fff;box-shadow:0 1px 4px rgba(0,0,0,.5);cursor:pointer;}
/* A 5px-tall track is a 5px-tall touch target. On a coarse pointer give the
   input a finger-sized box and move the visible 5px track into the track
   pseudo-element, so the slider looks identical but can actually be grabbed.
   Desktop keeps the original rendering untouched. */
@media (pointer:coarse){
.cl2k-page input[type=range]{height:40px;background:transparent;border-radius:0;}
.cl2k-page input[type=range]::-webkit-slider-runnable-track{height:5px;border-radius:3px;background:#2a3052;}
.cl2k-page input[type=range]::-webkit-slider-thumb{margin-top:-5px;}
.cl2k-page input[type=range]::-moz-range-track{height:5px;border-radius:3px;background:#2a3052;}
}
`}</style>
            <PageHeader
                title="CL2K Poster Maker"
                description="Turn a TMDB/TVDB/IMDB title into a DAPS-named CL2K asset — the full 4-asset studio"
                actions={
                    <span className="font-mono text-micro tracking-[0.6px] px-2.5 py-1 rounded-md bg-accent/12 text-accent self-center">
                        DEVELOP
                    </span>
                }
            />

            <ConfigBanner config={config} uploadStatus={uploadStatus} />

            {!item ? (
                <TitlePicker onPick={pickItem} toast={toast} />
            ) : (
                <Builder
                    key={selectionKey}
                    item={item}
                    config={config}
                    uploadStatus={uploadStatus}
                    onReset={resetItem}
                    onItemChange={patch => setItem(prev => (prev ? { ...prev, ...patch } : prev))}
                    toast={toast}
                />
            )}
        </div>
    );
};

const ConfigBanner = ({ config, uploadStatus }) => {
    if (config === null) return null;
    // Entries that actually route something (a claimed type + a real target).
    const folderCount = (config.local_folders || []).filter(
        f => (f?.path || '').trim() && (f?.types || []).length
    ).length;
    const driveCount = (config.gdrive_uploads || []).filter(
        d => (d?.folder_id || '').trim() && (d?.types || []).length
    ).length;
    const noLocations = folderCount === 0 && driveCount === 0;
    // Drive uploads are configured but there's no usable Sync GDrive OAuth
    // token, so every upload will fail (a service account can't own files in a
    // personal Drive).
    const uploadNoToken = uploadStatus?.gdrive_configured && uploadStatus?.token_ok === false;
    return (
        <>
            {/* Config strip — the non-visual knobs live in Module Settings; the
                save locations are shown read-only since there's no inline-save
                backend, with a link back to edit them. */}
            <section className="mt-4 flex flex-wrap items-center gap-x-6 gap-y-2 px-4 py-[11px] bg-surface border border-border rounded-[10px] text-dense">
                <span className="flex items-center gap-[7px] text-fg-subtle">
                    Save locations
                    <span className="inline-flex items-center h-7 px-2.5 rounded-md bg-surface-inset border border-border font-mono text-meta text-fg-muted">
                        {noLocations
                            ? 'none — download only'
                            : `${folderCount} folder${folderCount === 1 ? '' : 's'} · ${driveCount} Drive${driveCount === 1 ? '' : 's'}`}
                    </span>
                </span>
                <span className="text-fg-subtle">
                    Whiten logo{' '}
                    <span className={config.whiten_logo ? 'text-success' : 'text-fg-muted'}>
                        {config.whiten_logo ? 'yes' : 'no'}
                    </span>
                </span>
                <span className="text-fg-subtle">
                    AI provider{' '}
                    <span className="text-fg-muted">{config.ai_provider || 'none'}</span>
                </span>
                <HealReviewLink />
                <Link
                    to="/settings/modules/cl2k_maker"
                    className="ml-auto font-medium text-accent hover:underline"
                >
                    Edit in Module Settings →
                </Link>
            </section>

            {noLocations && (
                <div className="mt-2.5 flex items-center gap-2.5 px-3.5 py-2.5 rounded-[9px] bg-surface border border-border">
                    <span className="material-symbols-outlined text-accent text-[17px] shrink-0">
                        info
                    </span>
                    <span className="text-dense text-fg-muted">
                        No save locations configured — generated art isn&apos;t auto-saved but stays
                        downloadable here.{' '}
                        <Link
                            to="/settings/modules/cl2k_maker"
                            className="text-accent hover:underline"
                        >
                            Add folders or Drives in Module Settings.
                        </Link>
                    </span>
                </div>
            )}
            {uploadNoToken && (
                <div className="mt-2.5 flex items-center gap-2.5 px-3.5 py-2.5 rounded-[9px] bg-warning/10 border border-warning/30">
                    <span className="material-symbols-outlined text-warning text-[17px] shrink-0">
                        warning
                    </span>
                    <span className="text-dense text-fg-muted">
                        Google Drive uploads configured but no OAuth token — uploads will fail,
                        local saves still work.{' '}
                        <Link
                            to="/settings/modules/cl2k_maker"
                            className="text-warning hover:underline"
                        >
                            Connect Drive →
                        </Link>
                    </span>
                </div>
            )}
        </>
    );
};

export default Cl2kMakerPage;
