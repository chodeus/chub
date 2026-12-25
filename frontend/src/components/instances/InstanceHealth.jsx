import StatusDot from '../ui/StatusDot.jsx';

/** A card's verdict (the health check first, else the last Test), with its ping and sync state. */
export const InstanceHealth = ({ isTesting, healthStatus, connectionStatus, notSynced }) => {
    const hs = healthStatus?.status;
    const dotStatus = isTesting
        ? 'running'
        : hs === 'healthy'
          ? 'success'
          : hs === 'unhealthy'
            ? 'error'
            : connectionStatus
              ? connectionStatus.success
                  ? 'success'
                  : 'error'
              : 'idle';
    const healthLabel = isTesting
        ? 'Testing'
        : hs
          ? hs
          : connectionStatus
            ? connectionStatus.success
                ? 'Healthy'
                : 'Failed'
            : 'Not tested';
    const healthTone =
        dotStatus === 'success'
            ? 'text-success'
            : dotStatus === 'error'
              ? 'text-error'
              : dotStatus === 'running'
                ? 'text-accent'
                : 'text-fg-muted';
    const ping = healthStatus?.response_time_ms;

    const healthMeta = [ping != null && `${ping} ms`, notSynced && 'not synced']
        .filter(Boolean)
        .join(' · ');

    return (
        <div className="flex flex-col items-end gap-1 shrink-0 mr-1">
            <span className={`flex items-center gap-1.5 text-xs font-semibold ${healthTone}`}>
                <StatusDot status={dotStatus} size={7} ring={false} />
                <span className="capitalize">{healthLabel}</span>
            </span>
            {healthMeta && <span className="font-mono text-meta text-fg-subtle">{healthMeta}</span>}
        </div>
    );
};
