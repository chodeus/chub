import { useMemo } from 'react';
import { useApiData } from '../../hooks/useApiData.js';
import { postersAPI } from '../../utils/api/posters.js';

// Compact "5d ago" relative time for the GDrive last-sync stat.
const relTime = ts => {
    if (!ts) return '—';
    const diff = Date.now() - ts;
    if (diff < 0) return 'just now';
    const d = Math.floor(diff / 86400000);
    if (d > 0) return `${d}d ago`;
    const h = Math.floor(diff / 3600000);
    if (h > 0) return `${h}h ago`;
    const m = Math.floor(diff / 60000);
    return m > 0 ? `${m}m ago` : 'just now';
};

// Epoch ms, 0 when unparseable. gdrive_stats.last_updated is "YYYYMMDD", which
// `new Date()` can't read; other values take the native parse.
const parseSyncDate = v => {
    if (!v) return 0;
    const s = String(v);
    if (/^\d{8}$/.test(s)) {
        const t = new Date(+s.slice(0, 4), +s.slice(4, 6) - 1, +s.slice(6, 8)).getTime();
        return Number.isNaN(t) ? 0 : t;
    }
    const t = new Date(s).getTime();
    return Number.isNaN(t) ? 0 : t;
};

// Human-readable byte size for the synced-library storage stat (GB and TB to 1 decimal,
// stepping MB→GB→TB). 0 / falsy → '—'.
const formatBytes = bytes => {
    const b = Number(bytes) || 0;
    if (b <= 0) return '—';
    const gb = b / 1024 ** 3;
    if (gb >= 1024) return `${(gb / 1024).toFixed(1)} TB`;
    if (gb >= 1) return `${gb.toFixed(1)} GB`;
    return `${(b / 1024 ** 2).toFixed(0)} MB`;
};

const summarize = payload => {
    const s = payload?.data || {};
    const gdrive = Array.isArray(s.gdrive_stats) ? s.gdrive_stats : [];
    const lastSync = gdrive.reduce((latest, g) => {
        const t = parseSyncDate(g.last_updated);
        return t > latest ? t : latest;
    }, 0);
    const storageBytes = gdrive.reduce((a, g) => a + (Number(g.size_bytes) || 0), 0);
    return {
        cached: s.poster_cache_count || 0,
        storageBytes,
        lastSync,
        sources: gdrive.length,
    };
};

const UNREAD = 'could not be loaded';

const Stat = ({ label, value, tone = 'text-fg', sub }) => (
    <div className="rounded-xl bg-surface border border-border p-4">
        <div className="eyebrow">{label}</div>
        <div className={`font-display text-2xl font-bold mt-1.5 ${tone}`}>{value}</div>
        <div className="text-xs text-fg-subtle mt-1">{sub}</div>
    </div>
);

/** The strip above the Assets grid; every figure comes from /posters/stats. */
export const AssetStats = () => {
    const { data, error } = useApiData({
        apiFunction: postersAPI.fetchStatistics,
        options: { showErrorToast: false },
    });
    const stats = useMemo(() => summarize(data), [data]);
    const sources = `${stats.sources} GDrive source${stats.sources === 1 ? '' : 's'}`;
    return (
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
            <Stat
                label="CACHED ASSETS"
                value={data ? stats.cached.toLocaleString() : '—'}
                sub={error ? UNREAD : 'posters + artwork'}
            />
            <Stat
                label="LIBRARY SIZE"
                value={formatBytes(stats.storageBytes)}
                sub={error ? UNREAD : 'across synced GDrives'}
            />
            <Stat
                label="LAST SYNC"
                value={relTime(stats.lastSync)}
                tone="text-accent"
                sub={error ? UNREAD : data ? sources : 'GDrive sources'}
            />
        </div>
    );
};
