import { jobsAPI } from '../../utils/api/jobs.js';
import { countOf } from '../../utils/tools.js';

// poster_cleanarr's MODE_LABELS "ed" forms, for the modes a page run can use.
const DONE = { move: 'Moved', remove: 'Removed', restore: 'Restored', clear: 'Cleared' };

/** One pass's sentence, or '' when it acted on nothing. */
const passText = (verb, pass, one) =>
    verb && pass?.count ? `${verb} ${countOf(pass.count, one)} (${pass.size_human}).` : '';

/** A pass the run was asked for but could not do; its log line says why. */
const skipText = (pass, check) =>
    pass?.skipped ? `Skipped the ${check} check (see the log).` : '';

/** What a finished cleanup did and skipped, from the run counts its job kept; '' when neither. */
export const cleanupSummary = result => {
    const { bloat, stale, orphan } = result;
    const skipped = bloat?.ignored_non_overlay;
    const parts = [
        passText(DONE[result.mode], bloat, 'bloat image'),
        passText(DONE[stale?.mode], stale, 'stale duplicate'),
        passText(DONE[orphan?.mode], orphan, 'orphaned asset'),
        skipText(stale, 'stale-duplicate'),
        skipText(orphan, 'orphan'),
        skipped
            ? `Skipped ${countOf(skipped, 'bloat image')} without the Kometa overlay tag (Overlays only is on).`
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
