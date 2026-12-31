import { useEffect, useRef } from 'react';

import { cl2kMakerAPI } from '../../utils/api/cl2k_maker.js';
import { streamTokenParam } from '../../utils/api/streamAuth.js';

// Bottom-banner labels; empty = no banner / auto label. "Specials" is NOT here: it's
// season 0, made via the Season box.
export const BAND_LABEL_OPTIONS = [
    { value: '', label: 'None' },
    { value: 'COMPLETE LIMITED SERIES', label: 'Complete Limited Series' },
];

// Wordmark logos first: TMDB's "logos" include portrait character art that renders
// tiny. Only orders, stable within a group; unknown sizes rank as wordmarks.
export const sortWordmarkFirst = logos =>
    logos
        .map((l, i) => [l, i])
        .sort(([a, ai], [b, bi]) => {
            const score = x => (x.width && x.height && x.width / x.height < 1.4 ? 1 : 0);
            return score(a) - score(b) || ai - bi;
        })
        .map(([l]) => l);

// Why an AI erase can't run, or null. Mirrors the backend's unavailable_reason(): keep
// in step. api_key reads back as '********' when set.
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

// Identity of an uploaded asset, for keying masks/previews. Name + length or a head
// slice alone can collide, so sample the encoded head and tail too.
export const customSig = c =>
    c
        ? `${c.name}:${c.b64?.length ?? 0}:${(c.b64 ?? '').slice(0, 32)}:${(c.b64 ?? '').slice(-32)}`
        : null;

/** Live-mount flag for the background season polls. */
// Set on mount too: a StrictMode double-mount runs the cleanup first.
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
// Shared, so the mounted re-check AFTER a request can't drift between the callers.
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
// `outcome` / `failed` may be missing: an older payload gets the plain success line.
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

// Stored art path → browser URL. Local Plex art goes through the proxy with the stream
// token (BLANK_IMAGE until minted); a bare path is a TMDB CDN key.
export const urlForPath = path => {
    if (!path) return path;
    if (path.startsWith('/api/')) {
        const token = streamTokenParam();
        return token ? `${path}&token=${encodeURIComponent(token)}` : BLANK_IMAGE;
    }
    return path.startsWith('http') ? path : `${TMDB_CDN}${path}`;
};

// Tiles must never pull the full-size asset: a TMDB original is ~1.2 MB, its w500 ~28
// KB. Only TMDB CDN URLs can be resized; others pass through.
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
// Don't use a raw FileReader: a failed read with no onerror never settles.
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

// Toast for a save/generate with its partial failures: data.upload_error / save_error,
// and data.not_routed when no configured location claims the type.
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
