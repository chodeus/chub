import { jobsAPI } from '../../utils/api/jobs.js';

// poster_cleanarr's MODE_LABELS "ed" forms, for the modes a page run can use.
const DONE = { move: 'Moved', remove: 'Removed', restore: 'Restored', clear: 'Cleared' };

const count = (n, one, many) => `${n.toLocaleString()} ${n === 1 ? one : many}`;

/** One pass's sentence, or '' when it acted on nothing. */
const passText = (verb, pass, one, many) =>
    verb && pass?.count ? `${verb} ${count(pass.count, one, many)} (${pass.size_human}).` : '';

/** A pass the run was asked for but could not do; its log line says why. */
const skipText = (pass, check) =>
    pass?.skipped ? `Skipped the ${check} check (see the log).` : '';

/** What a finished cleanup did and skipped, from the run counts its job kept; '' when neither. */
export const cleanupSummary = result => {
    const { bloat, stale, orphan } = result;
    const skipped = bloat?.ignored_non_overlay;
    const parts = [
        passText(DONE[result.mode], bloat, 'bloat image', 'bloat images'),
        passText(DONE[stale?.mode], stale, 'stale duplicate', 'stale duplicates'),
        passText(DONE[orphan?.mode], orphan, 'orphaned asset', 'orphaned assets'),
        skipText(stale, 'stale-duplicate'),
        skipText(orphan, 'orphan'),
        skipped
            ? `Skipped ${count(skipped, 'bloat image', 'bloat images')} without the Kometa overlay tag (Overlays only is on).`
            : '',
    ].filter(Boolean);
    return parts.join(' ');
};

/** A finished cleanup job's run counts, or null when they cannot be read. */
export const readCleanupResult = async jobId => {
    try {
        const res = await jobsAPI.getJob(jobId, { useCache: false });
        return JSON.parse(res?.data?.job?.result || 'null')?.data?.result || null;
    } catch {
        return null;
    }
};
