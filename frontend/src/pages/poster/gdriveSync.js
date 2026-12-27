/** Epoch ms of a GDrive source's last finished sync; null when none is recorded. */
export const lastSyncedMs = source => {
    const ms = Date.parse(source.last_synced ?? '');
    return Number.isNaN(ms) ? null : ms;
};

/** The newest last sync among the sources; null when none is recorded. */
export const latestSyncMs = sources => {
    const times = sources.map(lastSyncedMs).filter(ms => ms !== null);
    return times.length > 0 ? Math.max(...times) : null;
};
