import { useEffect, useRef } from 'react';

import { cl2kMakerAPI } from '../../utils/api/cl2k_maker.js';
import { streamTokenParam } from '../../utils/api/streamAuth.js';

// CL2K bottom-banner labels (from the template). Empty = no banner / auto label.
// "Specials" is NOT here — it's a season (0), made via the Season box, which both
// files as `- Specials` and renders the SPECIALS label.
export const BAND_LABEL_OPTIONS = [
    { value: '', label: 'None' },
    { value: 'COMPLETE LIMITED SERIES', label: 'Complete Limited Series' },
];

// Wordmark logos first. TMDB's "logos" array is polluted with portrait
// character art (full-body Goku/Vegeta/etc. renders) that whiten into line-art
// garbage and render tiny in the landscape CL2K logo zone. Real title wordmarks
// are wide (aspect ≳ 1.4); push tall/portrait images to the end. Stable within
// each group; unknown-dimension logos (fanart/Plex clearlogos — already proper
// wordmarks) rank with the wordmarks. Hides nothing — just orders. Shared by the
// Builder source pickers and the merged asset-tab lists.
export const sortWordmarkFirst = logos =>
    logos
        .map((l, i) => [l, i])
        .sort(([a, ai], [b, bi]) => {
            const score = x => (x.width && x.height && x.width / x.height < 1.4 ? 1 : 0);
            return score(a) - score(b) || ai - bi;
        })
        .map(([l]) => l);

// Why an AI erase can't run, or null when it can. Mirrors the backend's
// unavailable_reason() case for case — keep them in step. api_key reads back as
// '********' when set (redacted) and '' when unset.
export const aiUnavailableReason = config => {
    const provider = config?.ai_provider || 'none';
    if (provider === 'none')
        return 'AI provider is “none” — enable one in Module Settings or this has no effect.';
    if (provider === 'openai')
        return config?.api_key
            ? null
            : 'No API key set for this provider — add one in Module Settings.';
    if (provider === 'lama_sidecar')
        return config?.ai_endpoint
            ? null
            : 'No AI Endpoint set — add your LaMa container URL in Module Settings.';
    return `Unknown AI provider “${provider}” — choose one in Module Settings.`;
};

// Detection is sidecar-only: /detect-text rejects every other provider, so the
// button has to be withheld rather than offered and failed.
export const lamaDetectReady = config =>
    config?.ai_provider === 'lama_sidecar' && !aiUnavailableReason(config);

// Stable identity for an uploaded image ({ b64, name }) in change-detection
// signatures. A b64-prefix slice can collide: the first ~24 bytes of a JPEG are
// a format header that different files from the same exporter share.
// Identity of an uploaded asset, for keying masks/previews to the image they were
// made for. Name+length alone collides (same filename is normal), so sample the
// encoded head and tail too — for real image data those carry the header fields
// and the trailing checksum.
export const customSig = c =>
    c
        ? `${c.name}:${c.b64?.length ?? 0}:${(c.b64 ?? '').slice(0, 32)}:${(c.b64 ?? '').slice(-32)}`
        : null;

/** Live-mount flag for the background season polls. */
// Set (not just cleared) on mount: a StrictMode double-mount runs the cleanup
// first, which would otherwise leave the flag stuck false for the real mount.
export const useMountedRef = () => {
    const ref = useRef(true);
    useEffect(() => {
        ref.current = true;
        return () => {
            ref.current = false;
        };
    }, []);
    return ref;
};

/** Poll a season batch to its terminal status; null = the caller unmounted. */
// The batch outlives a request timeout, so it is polled rather than awaited.
// Both callers share this so the mounted re-check AFTER each request — the one
// that stops a post-unmount progress update — can't drift between them.
export const pollSeasonsBatch = async (jobId, mountedRef, onProgress) => {
    // Transient poll errors are tolerated, but a run of them (job evicted /
    // server gone) throws, so the button never sticks in a spinner forever.
    let fails = 0;
    while (true) {
        await new Promise(r => setTimeout(r, 1500));
        if (!mountedRef.current) return null;
        let d;
        try {
            d = (await cl2kMakerAPI.seasonsStatus(jobId))?.data;
        } catch {
            if (++fails >= 10) throw new Error('Lost contact with the season job');
            continue;
        }
        if (!mountedRef.current) return null; // unmounted while that request ran
        if (!d) {
            if (++fails >= 10) throw new Error('Lost contact with the season job');
            continue;
        }
        fails = 0;
        onProgress(`${d.done}/${d.total}`);
        if (d.status === 'done' || d.status === 'error') return d;
    }
};

/** Terminal toast for a season batch, including the partial-failure case. */
// `outcome` / `failed` are additive backend fields — an older payload omits them
// and falls through to the plain success line.
export const seasonsBatchToast = (toast, d) => {
    if (d?.status === 'error') {
        toast.error(d?.error || 'Season generation failed');
        return;
    }
    const failed = d?.failed ?? 0;
    if (d?.outcome === 'partial' && failed > 0) {
        toast.warning(
            `Seasons: ${d?.generated ?? 0}/${d?.total ?? 0} generated — ${failed} failed`
        );
        return;
    }
    toast.success(`Seasons: ${d?.generated ?? 0}/${d?.total ?? 0} generated`);
};

// Map a deep-link / paste media type onto the kind strings the maker uses.
export const normalizeKind = t => {
    const v = (t || '').toLowerCase();
    if (v === 'movie') return 'movie';
    if (v === 'collection') return 'collection';
    if (v === 'tv' || v === 'series' || v === 'show') return 'show';
    return 'movie';
};

const TMDB_CDN = 'https://image.tmdb.org/t/p/original';
// 1x1 transparent gif shown until the stream token arrives (see useStreamToken).
const BLANK_IMAGE = 'data:image/gif;base64,R0lGODlhAQABAAAAACH5BAEKAAEALAAAAAABAAEAAAICTAEAOw==';

// Turn a stored art path into a browser <img>/fetch URL. Local Plex art is a
// token-free CL2K proxy path (/api/cl2k-maker/plex-art?src=...); append the
// short-lived stream token (BLANK_IMAGE until it's minted, then useStreamToken
// re-renders). Absolute URLs (fanart / remote Plex) pass through; bare paths are
// TMDB CDN keys.
export const urlForPath = path => {
    if (!path) return path;
    if (path.startsWith('/api/')) {
        const token = streamTokenParam();
        return token ? `${path}&token=${encodeURIComponent(token)}` : BLANK_IMAGE;
    }
    return path.startsWith('http') ? path : `${TMDB_CDN}${path}`;
};

// Picker grids show hundreds of tiles at once, so they must never pull the
// full-size asset: one original TMDB backdrop is ~1.2 MB (and ~33 MB decoded)
// where the w500 rendition is ~28 KB. Enough for any tile, and the difference
// is what keeps a phone's tab alive. Only TMDB CDN URLs can be resized this
// way — fanart / Plex-proxy / upload URLs pass through untouched.
const TMDB_CDN_THUMB = 'https://image.tmdb.org/t/p/w500';

export const thumbUrl = path => {
    const url = urlForPath(path);
    return typeof url === 'string' && url.startsWith(TMDB_CDN)
        ? TMDB_CDN_THUMB + url.slice(TMDB_CDN.length)
        : url;
};

export const slugify = s =>
    (s || '')
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, '-')
        .replace(/(^-|-$)/g, '');

export const parseSeasonList = s =>
    (s || '')
        .split(',')
        .map(x => parseInt(x.trim(), 10))
        .filter(n => Number.isInteger(n) && n >= 0);

/** Read a File/Blob as a data URL — the ONE FileReader wrapper of the CL2K maker. */
// Every raw `new FileReader()` in its files must route through this: a read that fails
// with no onerror never settles, hanging whatever spinner awaits it.
export const readFileAsDataURL = fileOrBlob =>
    new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result));
        reader.onerror = () => reject(reader.error || new Error('Could not read the image'));
        reader.onabort = () => reject(new Error('Image read was cancelled'));
        reader.readAsDataURL(fileOrBlob);
    });

// WebKit cancels a download whose blob URL is revoked in the same task as the
// click (the .psd export), so the revoke waits a beat instead.
const DOWNLOAD_REVOKE_DELAY_MS = 1000;

export const downloadBlob = (blob, filename) => {
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), DOWNLOAD_REVOKE_DELAY_MS);
};

// Toast for a save/generate that also surfaces partial-target failures (some
// folder/Drive copies missed while others landed) so the user isn't left
// guessing. Backend returns data.upload_error / data.save_error on the save
// response, and data.not_routed when no configured location claims the type.
export const savedToast = (toast, data, verb = 'Saved') => {
    const file = data?.file || 'poster';
    if (data?.not_routed) {
        toast.info(
            'Not auto-saved — nothing is routed to receive this artwork type. Use Download, or adjust save locations in Module Settings.'
        );
        return;
    }
    if (data?.upload_error || data?.save_error) {
        const missed = [data.save_error, data.upload_error].filter(Boolean).join('; ');
        toast.error(`${verb} ${file}, but some targets failed: ${missed}`);
        return;
    }
    const local = data?.saved_local;
    const uploaded = data?.uploaded;
    // upload_pending: the Drive copy runs in background (past the request timeout)
    // — "not yet", not failure. Deferred saves have no local file either.
    if (data?.upload_pending) {
        toast.success(`${verb}: ${file} — uploading to Drive…`);
    } else if (local && uploaded) {
        toast.success(`${verb}: ${file} (local + Drive)`);
    } else if (uploaded && !local) {
        toast.success(`${verb} to Drive: ${file}`);
    } else {
        toast.success(`${verb}: ${file}`);
    }
};
