/** A coverage row's percentage to one decimal, or null when it has no items. Below 100 it never rounds up to 100. */
export const percentComplete = ({ total, percent_complete: percent }) => {
    if (!total) return null;
    return (percent < 100 ? Math.min(percent, 99.9) : percent).toFixed(1);
};
