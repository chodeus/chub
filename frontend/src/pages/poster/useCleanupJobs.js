import { useState, useCallback, useRef } from 'react';
import { useToast } from '../../contexts/ToastContext.jsx';
import { postersAPI } from '../../utils/api/posters.js';
import { TERMINAL_STATUSES, pollJobUntilDone } from '../../utils/jobPoll.js';
import { cleanupSummary, readCleanupResult } from './cleanarrSummary.js';

/** Starts Poster Cleanarr jobs and watches each one; `liveJobId` is the job the live log shows. */
export const useCleanupJobs = (pageAliveRef, loadKometaAssets) => {
    const toast = useToast();
    const [liveJobId, setLiveJobId] = useState(null);
    const [isEnqueuing, setIsEnqueuing] = useState(false);

    // Watched here, not by the log modal: hiding it stops its polling. `onEnd(status)`
    // runs on any end; `assetsTouched` false skips the Kometa list reload.
    const watchedJobsRef = useRef(new Set());
    const watchCleanupJob = useCallback(
        (jobId, label, onEnd, assetsTouched = true) => {
            // A deduped click joins a job already watched here: one watcher, one toast.
            if (watchedJobsRef.current.has(jobId)) return;
            watchedJobsRef.current.add(jobId);
            pollJobUntilDone(jobId, pageAliveRef.current).then(status => {
                watchedJobsRef.current.delete(jobId);
                // No end state (polling stopped or gave up): the run may still be going
                if (!TERMINAL_STATUSES.includes(status)) return;
                // Any terminal status: a run that failed part-way may still
                // have moved or removed stale and orphaned assets.
                if (assetsTouched) loadKometaAssets(true);
                onEnd?.(status);
                if (status === 'success')
                    readCleanupResult(jobId).then(result =>
                        toast.success(
                            (result && cleanupSummary(result)) ||
                                `${label} finished (job #${jobId})`
                        )
                    );
                if (status === 'error')
                    toast.error(`${label} failed (job #${jobId}): see the Jobs page`);
                else if (status === 'cancelled')
                    toast.warning(`${label} was cancelled (job #${jobId})`);
            });
        },
        [pageAliveRef, loadKometaAssets, toast]
    );

    // Enqueue a cleanup job, tail it in the live log modal and watch it; true once started.
    const startCleanupJob = useCallback(
        async (body, label, onEnd) => {
            setIsEnqueuing(true);
            try {
                const res = await postersAPI.runPlexMetadataCleanup(body);
                const jobId = res?.data?.job_id;
                if (!jobId) {
                    toast.error('Failed to start cleanup');
                    return false;
                }
                setLiveJobId(jobId);
                if (res.data.deduped) {
                    // Collapsed onto a run in flight: show that run; this request never applies.
                    toast.warning(
                        `Poster Cleanarr is already running (job #${jobId}) — try again once it finishes`
                    );
                    watchCleanupJob(jobId, 'Poster Cleanarr', null);
                    return false;
                }
                toast.success(`${label} started (job #${jobId})`);
                const assetsTouched = Boolean(
                    body.stale_duplicates_enabled || body.orphan_assets_enabled
                );
                watchCleanupJob(jobId, label, onEnd, assetsTouched);
                return true;
            } catch (err) {
                toast.error(err?.message || 'Failed to start cleanup');
                return false;
            } finally {
                setIsEnqueuing(false);
            }
        },
        [toast, watchCleanupJob]
    );

    return { liveJobId, setLiveJobId, isEnqueuing, startCleanupJob };
};
