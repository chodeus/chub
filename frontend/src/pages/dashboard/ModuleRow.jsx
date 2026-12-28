import { Link } from 'react-router';
import { StatusDot } from '../../components/ui';
import { humanize } from '../../utils/tools.js';
import {
    scheduleToNextFire,
    scheduleToHuman,
    formatTimeUntil,
    formatTimeAgo,
} from '../../utils/schedule.js';

const DOT_STATUSES = ['running', 'error', 'success'];

/** Keeps the action column in view while a narrow table scrolls sideways; the row must have a background. */
export const PINNED_ACTION = 'sticky right-0 -mr-5 pr-5 bg-inherit';

const SUB_TONES = {
    profile: { dot: 'bg-source-gdrive', pill: 'text-source-gdrive bg-source-gdrive/12' },
    block: { dot: 'bg-warning', pill: 'text-warning bg-warning/12' },
};

const subNextText = (sub, now) => {
    if (sub.enabled === false) return 'paused';
    const next = scheduleToNextFire(sub.schedule, now) || (sub.next_run && new Date(sub.next_run));
    return next ? formatTimeUntil(next, now) : '—';
};

const SubRow = ({ sub, now }) => {
    const enabled = sub.enabled !== false;
    const tones = SUB_TONES[sub.kind];
    const overrideKeys = Object.keys((sub.kind === 'block' && sub.overrides) || {});
    return (
        <div
            className="grid grid-cols-[1.7fr_1.5fr_0.9fr_1.3fr_86px] gap-3 items-center px-5 py-2.5 bg-surface-inset border-b border-border-light"
            style={{ boxShadow: 'inset 3px 0 0 var(--primary)', opacity: enabled ? 1 : 0.5 }}
        >
            <div className="flex items-center gap-2 min-w-0 pl-7">
                <span
                    className={`w-1.5 h-1.5 rounded-full shrink-0 ${tones.dot}`}
                    aria-hidden="true"
                />
                <span className="text-dense font-medium text-fg-muted truncate">{sub.label}</span>
                <span
                    className={`shrink-0 font-mono text-micro tracking-[0.4px] uppercase px-1.5 py-px rounded-[5px] ${tones.pill}`}
                >
                    {sub.kind}
                </span>
            </div>
            <div className="font-mono text-meta text-fg-data truncate">
                {scheduleToHuman(sub.schedule)}
            </div>
            <div className="font-mono text-meta text-fg-subtle truncate">
                {overrideKeys.join(', ')}
            </div>
            <div
                className={`font-mono text-meta truncate ${enabled ? 'text-fg-muted' : 'text-fg-subtle'}`}
            >
                {subNextText(sub, now)}
            </div>
            <div className="flex justify-end" />
        </div>
    );
};

const NameCell = ({ mod, dotStatus, expandable, isOpen }) => (
    <div className="flex items-center gap-2 min-w-0">
        <span
            className="w-3 flex items-center justify-center text-fg-subtle transition-transform"
            style={{
                visibility: expandable ? 'visible' : 'hidden',
                transform: isOpen ? 'rotate(90deg)' : 'rotate(0deg)',
            }}
            aria-hidden="true"
        >
            <span className="material-symbols-outlined text-[16px]">chevron_right</span>
        </span>
        <StatusDot status={dotStatus} />
        <Link
            to={`/logs?module=${encodeURIComponent(mod.name)}`}
            onClick={e => e.stopPropagation()}
            className="min-w-0 no-underline"
        >
            <div className="font-semibold text-dense text-fg truncate hover:text-accent">
                {humanize(mod.name)}
            </div>
            <div
                className="font-mono text-micro tracking-[0.5px] mt-0.5"
                style={{ color: mod.schedule ? 'var(--primary)' : 'var(--manual)' }}
            >
                {mod.schedule ? 'AUTO' : 'MANUAL'}
            </div>
        </Link>
    </div>
);

const NextCell = ({ isRunning, upcoming, now }) => {
    const planned = upcoming ? formatTimeUntil(upcoming.next, now) : '—';
    const plannedTone = planned === '—' ? 'text-fg-subtle' : 'text-fg-muted';
    return (
        <div className={`font-mono text-xs truncate ${isRunning ? 'text-accent' : plannedTone}`}>
            {isRunning ? 'running…' : planned}
        </div>
    );
};

const ActionCell = ({ jobId, onRun, onCancel }) => (
    <div className={`flex justify-end ${PINNED_ACTION}`} onClick={e => e.stopPropagation()}>
        {jobId ? (
            <button
                type="button"
                onClick={() => onCancel(jobId)}
                className="touch-expand h-[30px] px-3 rounded-[7px] bg-surface-inset border border-border text-accent text-xs font-semibold hover:bg-row-hover transition-colors"
                title="Cancel run"
            >
                Running
            </button>
        ) : (
            <button
                type="button"
                onClick={onRun}
                className="touch-expand h-[30px] px-3 rounded-[7px] bg-surface-inset border border-border text-fg-muted text-xs font-semibold hover:bg-row-hover transition-colors"
            >
                Run
            </button>
        )}
    </div>
);

/** One module of the Dashboard's table, with its schedule blocks and profiles below it while open. */
const ModuleRow = ({ mod, state, subRows, upcoming, now, isOpen, onToggle, onRun, onCancel }) => {
    const lastRun = mod.last_run || state?.last_run;
    // Live run-state wins over the persisted last-run status so an
    // in-progress job isn't hidden by a stale completed status.
    const lastStatus = state?.status || mod.last_run_status;
    const isRunning = lastStatus === 'running';
    const expandable = subRows.length > 0;
    return (
        <>
            <div
                className={`grid grid-cols-[1.7fr_1.5fr_0.9fr_1.3fr_86px] gap-3 items-center px-5 py-3.5 border-b border-border-light bg-surface transition-colors ${expandable ? 'cursor-pointer hover:bg-row-hover' : ''}`}
                onClick={expandable ? onToggle : undefined}
            >
                <NameCell
                    mod={mod}
                    dotStatus={DOT_STATUSES.includes(lastStatus) ? lastStatus : 'idle'}
                    expandable={expandable}
                    isOpen={isOpen}
                />
                <div className="font-mono text-xs text-fg-muted truncate">
                    {mod.schedule ? scheduleToHuman(mod.schedule) : 'Manual'}
                </div>
                <div className="font-mono text-xs text-fg-subtle truncate">
                    {lastRun ? formatTimeAgo(lastRun, now) : '—'}
                </div>
                <NextCell isRunning={isRunning} upcoming={upcoming} now={now} />
                <ActionCell
                    jobId={isRunning ? state?.job_id : null}
                    onRun={onRun}
                    onCancel={onCancel}
                />
            </div>
            {isOpen &&
                subRows.map(sub => (
                    <SubRow key={`${mod.name}:${sub.kind}:${sub.label}`} sub={sub} now={now} />
                ))}
        </>
    );
};

export default ModuleRow;
