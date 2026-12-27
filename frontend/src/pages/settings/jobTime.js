/** Whole seconds as "42s" or "3m 5s"; "-" for none. */
export const formatSeconds = seconds => {
    if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return '-';
    const s = Math.round(seconds);
    if (s < 60) return `${s}s`;
    const minutes = Math.floor(s / 60);
    const secs = s % 60;
    return `${minutes}m ${secs}s`;
};
