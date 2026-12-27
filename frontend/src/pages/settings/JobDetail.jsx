import Spinner from '../../components/ui/Spinner.jsx';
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
        <div className="col-span-full">
            <span className="text-fg-subtle capitalize block mb-1">Phases</span>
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

const isShown = value => value != null && value !== '' && typeof value !== 'object';

/** An opened job: its plain fields, phase timeline and error. */
export const JobDetail = ({ detail, loading, now, wide = false }) => {
    if (loading) return <Spinner size="small" text="Loading..." className="text-xs" />;
    if (!detail) return <span className="text-xs text-fg-subtle">No detail available</span>;
    return (
        <div className={`grid grid-cols-2 ${wide ? 'md:grid-cols-4 ' : ''}gap-2 text-xs`}>
            {Object.entries(detail)
                .filter(([, value]) => isShown(value))
                .map(([key, value]) => (
                    <div
                        key={key}
                        className="flex flex-col justify-center gap-1 px-3 py-2 rounded-lg bg-surface-alt"
                    >
                        <span className="text-fg-subtle capitalize block">
                            {key.replace(/_/g, ' ')}
                        </span>
                        <span className="text-fg break-words">{String(value)}</span>
                    </div>
                ))}
            <PhaseTimeline phases={detail.phases} now={now} />
            {detail.error && (
                <div className="col-span-full p-2 rounded bg-error/10 text-error text-xs">
                    {detail.error}
                </div>
            )}
        </div>
    );
};
