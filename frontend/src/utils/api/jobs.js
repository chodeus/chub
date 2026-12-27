/** Jobs API: the job queue under /api/jobs. */

import { apiCore } from './core.js';

export const jobsAPI = {
    /** Job statistics. */
    getStats: (options = {}) => {
        return apiCore.get('/jobs/stats', {
            useCache: true,
            cacheTTL: 30 * 1000, // 30 seconds cache for stats
            ...options,
        });
    },

    /** List jobs, optionally filtered by status, job_type or limit. */
    listJobs: (filters = {}, options = {}) => {
        const params = new URLSearchParams();

        if (filters.status) {
            params.append('status', filters.status);
        }
        if (filters.job_type) {
            params.append('job_type', filters.job_type);
        }
        if (filters.limit) {
            params.append('limit', filters.limit.toString());
        }

        const url = params.toString() ? `/jobs?${params.toString()}` : '/jobs';

        return apiCore.get(url, {
            useCache: true,
            cacheTTL: 10 * 1000, // 10 seconds cache for job lists
            ...options,
        });
    },

    /** One job's details. */
    getJob: (jobId, options = {}) => {
        return apiCore.get(`/jobs/${jobId}`, {
            useCache: true,
            cacheTTL: 5 * 1000, // 5 seconds cache for job details
            ...options,
        });
    },

    /** A job's log from `offset`, uncached so a stalled log can't hide its status. */
    tailJobLog: (jobId, offset = 0, maxBytes = 65536) => {
        const qs = new URLSearchParams();
        qs.set('offset', offset);
        qs.set('max_bytes', maxBytes);
        return apiCore.get(`/jobs/${jobId}/log-tail?${qs.toString()}`, { useCache: false });
    },

    /** Requeue a job. The endpoint accepts only error or success jobs. */
    retryJob: (jobId, options = {}) => {
        // The post clears only this job's cache; a refusal also means the list is out of date.
        return apiCore
            .post(`/jobs/${jobId}/retry`, {}, options)
            .finally(() => apiCore.clearCache('/jobs'));
    },

    /** Delete finished jobs (completed, errored or cancelled) older than `days`. */
    deleteOldJobs: (days = 30) => {
        return apiCore.delete(`/jobs/old?days=${days}`);
    },
};
