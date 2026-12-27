import React, { useState, useMemo, useCallback, useEffect, useRef } from 'react';
import { useApiData, useApiMutation } from '../../hooks/useApiData.js';
import { useModuleEvents } from '../../hooks/useModuleEvents.js';
import { useToast } from '../../contexts/ToastContext.jsx';
import { jobsAPI } from '../../utils/api/jobs.js';
import { modulesAPI } from '../../utils/api/modules.js';
import { LoadingButton, IconButton, PageHeader } from '../../components/ui';
import Spinner from '../../components/ui/Spinner.jsx';
import { formatDateTime } from '../../utils/datetime.js';
import { useUIState } from '../../contexts/UIStateContext.jsx';
import { JobDetail } from './JobDetail.jsx';
import { formatSeconds } from './jobTime.js';

const STATUS_FILTERS = [
    { key: 'all', label: 'All' },
    { key: 'running', label: 'Running' },
    { key: 'success', label: 'Success' },
    { key: 'error', label: 'Error' },
    { key: 'webhook', label: 'Webhook' },
];

const noJobsText = filter => {
    if (filter === 'all') return 'No jobs found';
    if (filter === 'webhook') return 'No webhook jobs found';
    return `No jobs found with status "${filter}"`;
};

// Trigger pill styling — scheduled (brand), manual (neutral), webhook (cyan).
const TRIGGER_STYLE = {
    scheduled: 'bg-primary/15 text-source-cl2k',
    manual: 'bg-surface-inset text-fg-data',
    webhook: 'bg-accent/12 text-accent',
};
const triggerOf = job => {
    const raw =
        job.trigger ||
        (job.type === 'webhook' || job.job_type === 'webhook' ? 'webhook' : 'manual');
    // A composite trigger ("scheduled:upgradinatorr_profiles") styles + reads as
    // its base ("scheduled"); the module column already carries the detail.
    return String(raw).split(':')[0];
};

// A job type can carry a trigger prefix (e.g. "scheduled:upgradinatorr_profiles").
// The trigger is already shown as its own pill, so drop the prefix and humanize.
const prettyType = raw => {
    if (!raw) return '-';
    const s = String(raw);
    const name = s.includes(':') ? s.split(':').pop() : s;
    return name.replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase());
};

// Status-dot colour for the table's STATUS cell.
const STATUS_DOT = {
    pending: 'bg-warning',
    running: 'bg-accent',
    completed: 'bg-success',
    success: 'bg-success',
    error: 'bg-error',
    cancelled: 'bg-fg-dim',
};

// The retry endpoint accepts error and success jobs only (api/jobs.py retry_job);
// JobStatus has no 'failed' member, so never branch on one.
const canRetry = job => job.status === 'error' || job.status === 'success';

const STATUS_COLORS = {
    pending: 'bg-warning/20 text-warning',
    running: 'bg-primary/20 text-fg',
    completed: 'bg-success/20 text-success',
    success: 'bg-success/20 text-success',
    error: 'bg-error/20 text-error',
    cancelled: 'bg-surface-alt/20 text-fg-muted',
};

export const JobsPage = () => {
    const toast = useToast();
    const { isMobile } = useUIState();
    const [activeFilter, setActiveFilter] = useState('all');
    const [expandedJobId, setExpandedJobId] = useState(null);
    const [jobDetail, setJobDetail] = useState(null);
    const [detailLoading, setDetailLoading] = useState(false);
    // Tracks the row whose detail is currently being loaded. Rapid toggling
    // can resolve out of order, so each async result checks this before
    // committing — otherwise a slow earlier fetch could render under a row the
    // user has since expanded to a different job.
    const detailReqRef = useRef(null);

    const handleToggleDetail = async (jobId, job) => {
        if (expandedJobId === jobId) {
            detailReqRef.current = null;
            setExpandedJobId(null);
            setJobDetail(null);
            return;
        }
        detailReqRef.current = jobId;
        setExpandedJobId(jobId);
        await loadDetail(jobId, job);
    };

    const loadDetail = async (jobId, job) => {
        setDetailLoading(true);
        try {
            const result = await jobsAPI.getJob(jobId);
            const detail = result?.data?.job || result?.data || {};

            // For running module jobs, also fetch live execution status
            if (
                job?.status === 'running' &&
                (job?.job_type === 'module_run' || job?.type === 'module_run')
            ) {
                try {
                    const moduleName = detail.module || job.module;
                    if (moduleName) {
                        const execStatus = await modulesAPI.getExecutionStatus(moduleName, jobId);
                        detail._executionStatus = execStatus?.data || null;
                    }
                } catch {
                    // Execution status is optional — don't fail the whole detail
                }
            }

            // Only commit if this is still the row the user is expanding.
            if (detailReqRef.current === jobId) {
                setJobDetail(detail);
            }
        } catch {
            if (detailReqRef.current === jobId) {
                setJobDetail(null);
            }
        } finally {
            if (detailReqRef.current === jobId) {
                setDetailLoading(false);
            }
        }
    };

    // While a job is expanded and still running/pending, re-fetch its detail
    // every few seconds so the phase timeline advances live. Bypasses the
    // getJob cache for freshness; stops once the job reaches a terminal status.
    useEffect(() => {
        if (expandedJobId == null) return undefined;
        const status = jobDetail?.status;
        if (status && status !== 'running' && status !== 'pending') return undefined;
        const id = setInterval(async () => {
            try {
                const result = await jobsAPI.getJob(expandedJobId, { useCache: false });
                const detail = result?.data?.job || result?.data || {};
                if (detailReqRef.current === expandedJobId) {
                    setJobDetail(prev => ({
                        ...detail,
                        _executionStatus: prev?._executionStatus,
                    }));
                }
            } catch {
                /* transient fetch error — keep the last detail */
            }
        }, 3000);
        return () => clearInterval(id);
    }, [expandedJobId, jobDetail?.status]);

    const [clearingOld, setClearingOld] = useState(false);

    const fetchJobsFiltered = useCallback(async () => {
        const filters = { limit: 100 };
        if (activeFilter === 'webhook') filters.job_type = 'webhook';
        else if (activeFilter !== 'all') filters.status = activeFilter;
        const result = await jobsAPI.listJobs(filters);
        return { filter: activeFilter, jobs: result?.data?.jobs || [] };
    }, [activeFilter]);

    const {
        data: statsData,
        isLoading: statsLoading,
        refresh: refreshStats,
    } = useApiData({
        apiFunction: jobsAPI.getStats,
        options: { showErrorToast: false },
    });

    const {
        data: jobsData,
        isLoading: jobsLoading,
        error: jobsError,
        refresh: refreshJobs,
    } = useApiData({
        apiFunction: fetchJobsFiltered,
        options: { showErrorToast: false },
        dependencies: [activeFilter],
    });

    const { execute: retryJob, isLoading: isRetrying } = useApiMutation(
        jobId => jobsAPI.retryJob(jobId),
        { successMessage: 'Job queued for retry' }
    );

    // SSE real-time updates
    const handleStatusChange = useCallback(() => {
        refreshStats();
        refreshJobs();
    }, [refreshStats, refreshJobs]);

    useModuleEvents({ onStatusChange: handleStatusChange });

    // Module execution history
    const { data: historyData } = useApiData({
        apiFunction: () => modulesAPI.fetchExecutionHistory(null, { limit: 20 }),
        options: { showErrorToast: false },
    });

    const executionHistory = useMemo(
        () => historyData?.data?.history || historyData?.data || [],
        [historyData]
    );

    const handleRefresh = useCallback(() => {
        refreshStats();
        refreshJobs();
    }, [refreshStats, refreshJobs]);

    const handleClearOld = useCallback(async () => {
        setClearingOld(true);
        try {
            await jobsAPI.deleteOldJobs(30);
            toast.success('Cleared finished jobs older than 30 days');
            refreshJobs();
            refreshStats();
        } catch {
            toast.error('Failed to clear old jobs');
        } finally {
            setClearingOld(false);
        }
    }, [toast, refreshJobs, refreshStats]);

    const handleRetry = async jobId => {
        await retryJob(jobId);
        refreshJobs();
        refreshStats();
        if (detailReqRef.current === jobId) await loadDetail(jobId);
    };

    const jobStats = useMemo(() => {
        const counts = statsData?.data?.status_counts || {};
        return {
            pending: counts.pending || 0,
            running: counts.running || 0,
            completed: counts.success || 0,
            failed: counts.error || 0,
        };
    }, [statsData]);

    // Null until this tab's list was read: a failed read keeps the last tab's data.
    const jobs = jobsData?.filter === activeFilter ? jobsData.jobs : null;

    // Tick every second so running-job durations update live. Keeps Date.now()
    // out of render (react-hooks/impure-function-during-render).
    const [now, setNow] = useState(() => Date.now());
    useEffect(() => {
        const id = setInterval(() => setNow(Date.now()), 1000);
        return () => clearInterval(id);
    }, []);

    // Fallback poll while any job is running/pending. The list otherwise only
    // refreshes on an SSE status-change event, but a completed webhook job may
    // not emit one — leaving it stuck at "running" so its live timer (now -
    // started_at) keeps ticking well past the real duration (the ~2-min counter
    // that then corrects to the true time on refresh). Polling transitions a
    // finished job promptly, capping any overshoot at the poll interval.
    const hasActiveJobs = jobStats.running > 0 || jobStats.pending > 0;
    useEffect(() => {
        if (!hasActiveJobs) return undefined;
        const id = setInterval(() => {
            refreshJobs();
            refreshStats();
        }, 3000);
        return () => clearInterval(id);
    }, [hasActiveJobs, refreshJobs, refreshStats]);

    // Duration sources, in priority order:
    //   1. result.data.duration — present on module_run success rows that opt in
    //   2. completed_at - started_at — written by the worker on every terminal
    //      transition (success/error/cancelled), so error rows and any job type
    //      without a result payload still get a real number
    //   3. now - started_at — live timer while the job is running/pending
    //   4. '-' — rows from before the started_at/completed_at columns existed
    const jobDuration = job => {
        try {
            const parsed = job.result ? JSON.parse(job.result) : null;
            const d = parsed?.data?.duration;
            if (typeof d === 'number') return formatSeconds(d);
        } catch {
            /* malformed result; fall through */
        }
        if (job.completed_at) {
            const start = job.started_at || job.received_at;
            if (start) {
                const ms = new Date(job.completed_at).getTime() - new Date(start).getTime();
                return formatSeconds(ms / 1000);
            }
        }
        if (job.status === 'running' || job.status === 'pending') {
            const start = job.started_at || job.received_at;
            if (start) return formatSeconds((now - new Date(start).getTime()) / 1000);
        }
        return '-';
    };

    const formatTime = ts => {
        if (!ts) return '-';
        return formatDateTime(ts);
    };

    if (statsLoading && !statsData && jobsLoading && !jobsData) {
        return <Spinner size="large" text="Loading jobs..." center />;
    }

    return (
        <div className="flex flex-col gap-5">
            <PageHeader
                title="Jobs"
                description="Queued, running and completed runs — retry failures or clear old jobs."
                actions={
                    <div className="flex items-center gap-2">
                        <LoadingButton
                            loading={clearingOld}
                            loadingText="Clearing…"
                            variant="ghost"
                            size="small"
                            icon="delete_sweep"
                            onClick={handleClearOld}
                        >
                            Clear &gt; 30d
                        </LoadingButton>
                        <IconButton
                            icon="refresh"
                            aria-label="Refresh jobs"
                            variant="ghost"
                            onClick={handleRefresh}
                        />
                    </div>
                }
            />

            {/* Stat strip */}
            <div
                className="flex items-stretch flex-wrap bg-surface border border-border rounded-xl overflow-hidden"
                style={{ boxShadow: '0 2px 16px -8px rgba(0,0,0,.6)' }}
            >
                {[
                    {
                        label: 'PENDING',
                        value: jobStats.pending,
                        tone: jobStats.pending > 0 ? 'text-warning' : 'text-fg-muted',
                    },
                    {
                        label: 'RUNNING',
                        value: jobStats.running,
                        tone: jobStats.running > 0 ? 'text-accent' : 'text-fg-muted',
                    },
                    { label: 'COMPLETED', value: jobStats.completed, tone: 'text-success' },
                    {
                        label: 'FAILED',
                        value: jobStats.failed,
                        tone: jobStats.failed > 0 ? 'text-error' : 'text-fg-subtle',
                    },
                ].map((s, i) => (
                    <React.Fragment key={s.label}>
                        {i > 0 && (
                            <div className="hidden sm:block w-px self-stretch bg-border my-3" />
                        )}
                        <div className="px-4 sm:px-[22px] py-3.5 flex flex-col gap-1.5 min-w-[116px] flex-1">
                            <span className="eyebrow">{s.label}</span>
                            <span className={`font-mono font-semibold text-lg ${s.tone}`}>
                                {s.value}
                            </span>
                        </div>
                    </React.Fragment>
                ))}
            </div>

            {/* Filter pills */}
            <div className="flex flex-wrap items-center gap-2">
                {STATUS_FILTERS.map(filter => (
                    <button
                        key={filter.key}
                        type="button"
                        onClick={() => setActiveFilter(filter.key)}
                        className={`touch-expand inline-flex items-center justify-center min-h-9 min-w-11 px-3 rounded-full font-mono text-dense font-medium cursor-pointer border transition-colors ${
                            activeFilter === filter.key
                                ? 'bg-primary/15 text-fg border-primary/40'
                                : 'bg-surface text-fg-muted border-border hover:text-fg'
                        }`}
                    >
                        {filter.label}
                    </button>
                ))}
            </div>

            {!jobsLoading && jobsError && (
                <p role="alert" className="text-center py-3 text-fg-muted">
                    {jobs
                        ? 'The jobs could not be refreshed. This list may be out of date.'
                        : 'The jobs could not be loaded.'}
                </p>
            )}

            {/* Job list */}
            {jobsLoading && !jobs ? (
                <Spinner size="medium" text="Loading jobs..." center />
            ) : !jobs ? null : jobs.length === 0 ? (
                <div className="text-center py-12 text-fg-muted">
                    <span className="material-symbols-outlined text-4xl mb-2 block">inbox</span>
                    {noJobsText(activeFilter)}
                </div>
            ) : isMobile ? (
                <div className="flex flex-col gap-2">
                    {jobs.map(job => {
                        const isOpen = expandedJobId === job.id;
                        const typeLabel = prettyType(job.module_name || job.job_type || job.type);
                        return (
                            <div
                                key={job.id}
                                className="border border-border rounded-lg bg-surface p-3 flex flex-col gap-2"
                            >
                                <div className="flex items-start justify-between gap-2">
                                    <span className="inline-block px-2 py-0.5 rounded bg-surface-alt text-fg text-xs font-medium break-words min-w-0">
                                        {typeLabel}
                                    </span>
                                    <span
                                        className={`shrink-0 px-2 py-0.5 rounded-full text-xs font-medium capitalize ${STATUS_COLORS[job.status] || 'bg-surface text-fg-muted'}`}
                                    >
                                        {job.status}
                                    </span>
                                </div>
                                <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-fg-muted">
                                    <span>
                                        <span className="text-fg-subtle">#</span>
                                        {job.id}
                                    </span>
                                    <span>{formatTime(job.received_at || job.created_at)}</span>
                                    <span>{jobDuration(job)}</span>
                                </div>
                                <div className="flex items-center justify-end gap-1">
                                    <IconButton
                                        icon={isOpen ? 'expand_less' : 'expand_more'}
                                        aria-label="Toggle detail"
                                        variant="ghost"
                                        onClick={() => handleToggleDetail(job.id, job)}
                                    />
                                    {canRetry(job) && (
                                        <LoadingButton
                                            loading={isRetrying}
                                            loadingText="..."
                                            variant="ghost"
                                            icon="replay"
                                            onClick={() => handleRetry(job.id)}
                                        >
                                            Retry
                                        </LoadingButton>
                                    )}
                                </div>
                                {isOpen && (
                                    <div className="border-t border-border pt-2">
                                        <JobDetail
                                            detail={jobDetail}
                                            loading={detailLoading}
                                            now={now}
                                        />
                                    </div>
                                )}
                            </div>
                        );
                    })}
                </div>
            ) : (
                <div className="border border-border rounded-lg overflow-hidden">
                    <table className="w-full text-sm table-fixed sm:table-auto">
                        <thead>
                            <tr className="bg-surface-alt border-b border-border eyebrow">
                                <th className="hidden sm:table-cell text-left px-4 py-3 font-medium">
                                    Job
                                </th>
                                <th className="text-left px-2 sm:px-4 py-3 font-medium">Module</th>
                                <th className="hidden sm:table-cell text-left px-4 py-3 font-medium">
                                    Trigger
                                </th>
                                <th className="text-left px-2 sm:px-4 py-3 font-medium">Status</th>
                                <th className="hidden sm:table-cell text-left px-4 py-3 font-medium">
                                    Duration
                                </th>
                                <th className="text-left px-2 sm:px-4 py-3 font-medium">Started</th>
                                <th className="text-right px-2 sm:px-4 py-3 font-medium">
                                    Actions
                                </th>
                            </tr>
                        </thead>
                        <tbody>
                            {jobs.map(job => (
                                <React.Fragment key={job.id}>
                                    <tr
                                        className="border-b border-border last:border-b-0 hover:bg-surface-alt/50 cursor-pointer"
                                        onClick={() => handleToggleDetail(job.id, job)}
                                    >
                                        <td className="hidden sm:table-cell px-4 py-3 font-mono text-xs text-fg-subtle">
                                            #{job.id}
                                        </td>
                                        <td className="px-2 sm:px-4 py-3 text-fg text-sm font-semibold break-all">
                                            {prettyType(
                                                job.module_name || job.job_type || job.type
                                            )}
                                        </td>
                                        <td className="hidden sm:table-cell px-4 py-3">
                                            <span
                                                className={`font-mono text-meta px-2 py-[3px] rounded-md ${TRIGGER_STYLE[triggerOf(job)] || TRIGGER_STYLE.manual}`}
                                            >
                                                {triggerOf(job)}
                                            </span>
                                        </td>
                                        <td className="px-2 sm:px-4 py-3">
                                            <span className="flex items-center gap-2 text-xs font-medium capitalize text-fg">
                                                <span
                                                    className={`w-[7px] h-[7px] rounded-full ${STATUS_DOT[job.status] || 'bg-fg-dim'}`}
                                                />
                                                {job.status}
                                            </span>
                                        </td>
                                        <td className="hidden sm:table-cell px-4 py-3 font-mono text-fg-muted text-xs">
                                            {jobDuration(job)}
                                        </td>
                                        <td className="px-2 sm:px-4 py-3 font-mono text-fg-subtle text-xs">
                                            {formatTime(job.received_at || job.created_at)}
                                        </td>
                                        <td className="px-2 sm:px-4 py-3 text-right">
                                            {canRetry(job) && (
                                                <button
                                                    type="button"
                                                    disabled={isRetrying}
                                                    onClick={e => {
                                                        e.stopPropagation();
                                                        handleRetry(job.id);
                                                    }}
                                                    className="touch-expand font-mono text-meta text-accent hover:underline disabled:opacity-50 cursor-pointer"
                                                >
                                                    {isRetrying ? '…' : 'Retry'}
                                                </button>
                                            )}
                                        </td>
                                    </tr>
                                    {expandedJobId === job.id && (
                                        <tr className="bg-surface-alt/30">
                                            <td colSpan={7} className="px-4 py-3">
                                                <JobDetail
                                                    detail={jobDetail}
                                                    loading={detailLoading}
                                                    now={now}
                                                    wide
                                                />
                                            </td>
                                        </tr>
                                    )}
                                </React.Fragment>
                            ))}
                        </tbody>
                    </table>
                </div>
            )}

            {/* Module Execution History */}
            {Array.isArray(executionHistory) && executionHistory.length > 0 && (
                <section>
                    <h2 className="font-display text-heading font-semibold text-fg mb-3">
                        Recent Module Executions
                    </h2>
                    <div className="space-y-1">
                        {executionHistory.map(entry => (
                            <div
                                key={entry.id}
                                className="flex items-center justify-between p-2 rounded bg-surface border border-border text-sm"
                            >
                                <div className="flex items-center gap-3">
                                    <span
                                        className={`w-2 h-2 rounded-full ${
                                            entry.status === 'success'
                                                ? 'bg-success'
                                                : entry.status === 'error'
                                                  ? 'bg-error'
                                                  : 'bg-surface-alt'
                                        }`}
                                    />
                                    <span className="text-fg font-medium">
                                        {entry.module_name ||
                                            entry.module ||
                                            entry.name ||
                                            entry.type ||
                                            '-'}
                                    </span>
                                </div>
                                <div className="flex items-center gap-3 text-xs text-fg-muted">
                                    <span className="capitalize">{entry.status}</span>
                                    {entry.duration != null && <span>{entry.duration}s</span>}
                                    {entry.completed_at && (
                                        <span>{formatDateTime(entry.completed_at)}</span>
                                    )}
                                </div>
                            </div>
                        ))}
                    </div>
                </section>
            )}
        </div>
    );
};

export default JobsPage;
