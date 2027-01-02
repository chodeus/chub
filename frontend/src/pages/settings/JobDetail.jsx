import { useMemo } from 'react';
import Spinner from '../../components/ui/Spinner.jsx';
import { LoadingButton } from '../../components/ui';
import { useToast } from '../../contexts/ToastContext.jsx';
import { copyText } from '../../utils/clipboard.js';
import { formatDateTime } from '../../utils/datetime.js';
import { humanize } from '../../utils/tools.js';
import { parseColumn, summarizeJob, triggerOf } from './jobSummary.js';
import { formatSeconds } from './jobTime.js';

// Icon + colour per phase status for the per-job phase timeline.
const PHASE_META = {
    success: { icon: 'check_circle', cls: 'text-success' },
    running: { icon: 'progress_activity', cls: 'text-fg animate-spin' },
    error: { icon: 'error', cls: 'text-error' },
    skipped: { icon: 'do_not_disturb_on', cls: 'text-fg-muted' },
    pending: { icon: 'schedule', cls: 'text-fg-subtle' },
};

// Running phases show a live-ticking elapsed time; finished phases show
// their recorded duration; pending/skipped show none.
const phaseTime = (phase, now) => {
    if (typeof phase.duration_s === 'number') return formatSeconds(phase.duration_s);
    if (phase.status !== 'running' || !phase.started_at) return '';
    return formatSeconds((now - new Date(phase.started_at).getTime()) / 1000);
};

const PhaseTimeline = ({ phases, now }) => {
    if (!Array.isArray(phases) || phases.length === 0) return null;
    return (
        <div>
            <span className="text-xs text-fg-subtle block mb-1">Phases</span>
            <div className="flex flex-col gap-1">
                {phases.map(phase => {
                    const meta = PHASE_META[phase.status] || PHASE_META.pending;
                    return (
                        // A phase run twice in one job has two entries: only the start tells them apart.
                        <div
                            key={`${phase.name}-${phase.started_at}`}
                            className="flex items-center justify-between gap-2 px-2 py-1 rounded bg-surface-alt"
                        >
                            <span className="flex items-center gap-1.5 min-w-0">
                                <span
                                    className={`material-symbols-outlined text-base leading-none ${meta.cls}`}
                                >
                                    {meta.icon}
                                </span>
                                <span className="text-fg truncate">{phase.name}</span>
                            </span>
                            <span className="text-fg-muted shrink-0 tabular-nums">
                                {phaseTime(phase, now)}
                            </span>
                        </div>
                    );
                })}
            </div>
        </div>
    );
};

/** What started a job, how far it is and when it ran: "Scheduled · Received 02/01/2027 10:00:00". */
const factsOf = job =>
    [
        job.trigger && humanize(triggerOf(job)),
        job.status === 'running' && job.progress > 0 && `${job.progress}% done`,
        job.received_at && `Received ${formatDateTime(job.received_at)}`,
        job.status === 'pending' &&
            job.scheduled_at &&
            `Starts after ${formatDateTime(job.scheduled_at)}`,
        job.completed_at && `Finished ${formatDateTime(job.completed_at)}`,
        (job.attempts > 1 || job.error) &&
            job.max_attempts &&
            `Attempt ${job.attempts} of ${job.max_attempts}`,
    ].filter(Boolean);

const Lines = ({ lines, className = 'text-fg' }) =>
    lines.map(line => (
        <span key={line} className={`block whitespace-pre-wrap wrap-anywhere ${className}`}>
            {line}
        </span>
    ));

/** The stored job as indented JSON, folded, with a copy button. */
const RawData = ({ job }) => {
    const toast = useToast();
    const text = useMemo(() => {
        const columns = { payload: parseColumn(job.payload), result: parseColumn(job.result) };
        return JSON.stringify({ ...job, ...columns }, null, 2);
    }, [job]);
    const handleCopy = async () => {
        try {
            await copyText(text);
            toast.success('Raw data copied');
        } catch {
            toast.error('The raw data could not be copied');
        }
    };
    return (
        <details>
            <summary className="cursor-pointer text-xs text-fg-subtle hover:text-fg">
                Raw data
            </summary>
            <div className="mt-2 flex flex-col items-start gap-2">
                <LoadingButton
                    variant="ghost"
                    size="small"
                    icon="content_copy"
                    onClick={handleCopy}
                >
                    Copy
                </LoadingButton>
                <pre className="w-full max-h-80 overflow-auto p-3 rounded-lg bg-surface-alt text-fg text-xs font-mono whitespace-pre-wrap wrap-anywhere">
                    {text}
                </pre>
            </div>
        </details>
    );
};

/** An opened job in words: what it was for, what it did, its error, phases and raw data. */
export const JobDetail = ({ detail, loading, now }) => {
    const summary = useMemo(() => (detail ? summarizeJob(detail) : null), [detail]);
    if (loading) return <Spinner size="small" text="Loading..." className="text-xs" />;
    if (!detail) return <span className="text-xs text-fg-subtle">No detail available</span>;
    return (
        <div className="flex flex-col gap-3 text-sm">
            <div>
                <span className="block font-semibold text-fg wrap-anywhere">{summary.title}</span>
                <span className="block text-xs text-fg-subtle">{factsOf(detail).join(' · ')}</span>
            </div>
            {/* A job that succeeded on a retry keeps the error of the try before. */}
            {detail.error && detail.status !== 'success' && (
                <div className="p-2 rounded bg-error/10 text-error wrap-anywhere">
                    {detail.error}
                </div>
            )}
            {summary.warnings.length > 0 && (
                <div>
                    <Lines lines={summary.warnings} className="text-warning" />
                </div>
            )}
            {summary.lines.length > 0 && (
                <div>
                    <Lines lines={summary.lines} />
                </div>
            )}
            {summary.groups.map(({ key, heading, text }) => (
                <div key={key}>
                    {heading && (
                        <span className="text-xs text-fg-subtle block mb-1 wrap-anywhere">
                            {heading}
                        </span>
                    )}
                    <span className="block whitespace-pre-wrap wrap-anywhere text-fg">{text}</span>
                </div>
            ))}
            <PhaseTimeline phases={detail.phases} now={now} />
            <RawData job={detail} />
        </div>
    );
};
