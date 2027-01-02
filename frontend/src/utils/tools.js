/** snake_case to Title Case for display; '' for any non-string. */
export function humanize(key) {
    if (typeof key !== 'string') return '';
    return key
        .replace(/_/g, ' ') // Replace underscores with spaces
        .replace(/\b\w/g, char => char.toUpperCase()); // Capitalize first letter of each word
}

/** A count with its noun: "1 image", "1,204 images". */
export const countOf = (n, one) => `${n.toLocaleString()} ${n === 1 ? one : `${one}s`}`;

/** Bytes as `n.n UNIT` in 1024 steps; '0 B' for 0 or none. */
export const formatBytes = bytes => {
    if (!bytes) return '0 B';
    const u = ['B', 'KB', 'MB', 'GB', 'TB'];
    let n = bytes;
    let i = 0;
    while (n >= 1024 && i < u.length - 1) {
        n /= 1024;
        i += 1;
    }
    return `${n.toFixed(1)} ${u[i]}`;
};
