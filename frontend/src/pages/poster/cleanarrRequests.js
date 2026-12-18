import { postersAPI } from '../../utils/api/posters.js';
import { pollJobUntilDone } from '../../utils/jobPoll.js';

export const ORPHAN_DELETE_ERRORS = {
    409: 'No longer an orphan — list refreshed',
    503: 'Orphan check unavailable — nothing was deleted',
};

// While the scan says deletes_off, the server refuses variant deletes
export const VARIANT_DELETES_OFF =
    "Off: Plex's database is not on a local disk (the scan warning says how to fix it)";

// A Make active failure: the server's own text when it names the setting to fix
export const setActiveError = (err, fallback) =>
    err?.data?.error_code === 'NO_PLEX_INSTANCE' ? err.message : fallback;

export const VARIANT_DELETE_ERRORS = {
    409: 'Plex is using this variant now — it was not deleted',
    503: 'Could not check Plex — nothing was deleted',
};

// Delete variants one at a time; the server keeps (409) any that Plex uses now.
export async function deleteVariants(paths) {
    const deleted = new Set();
    let inUse = 0;
    let failed = 0;
    for (const path of paths) {
        try {
            await postersAPI.deletePlexMetadataVariant(path);
            deleted.add(path);
        } catch (err) {
            if (err?.status === 409) inUse += 1;
            else failed += 1;
        }
    }
    return { deleted, inUse, failed };
}

export function variantDeleteSummary(prefix, { deleted, inUse, failed }) {
    const parts = [`${prefix}${deleted.size}`];
    if (inUse) parts.push(`${inUse} in use by Plex`);
    if (failed) parts.push(`${failed} failed`);
    return parts.join(', ');
}

// The Kometa stale/orphan scan, or null once `token` is cancelled. `force` rescans
// first: a cleanup run or Run scan must never be answered from the cached walk.
export async function readKometaAssets(force, token) {
    if (!force) {
        const res = await postersAPI.scanKometaAssets();
        const data = res?.data || {};
        if (!data.scan_required) return data;
    }
    // The walk runs in a background job, off the server's event loop. A delete
    // landing mid-walk discards that walk (scan_required again), so retry.
    for (let attempt = 0; attempt < 3; attempt += 1) {
        const enq = await postersAPI.enqueueKometaAssetsScan();
        const jobId = enq?.data?.job_id;
        if (!jobId) throw new Error('Kometa scan was not queued');
        const status = await pollJobUntilDone(jobId, token);
        if (token.cancelled) return null;
        if (status !== 'success') throw new Error(`Kometa scan ended: ${status}`);
        const res = await postersAPI.scanKometaAssets();
        const data = res?.data || {};
        if (!data.scan_required) return data;
    }
    throw new Error('Kometa scan kept being superseded');
}
