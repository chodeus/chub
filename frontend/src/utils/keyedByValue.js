// React keys for a list whose values may repeat: each value with its occurrence count.
export const keyedByValue = (items, valueOf) => {
    const seen = new Map();
    return items.map((item, index) => {
        const value = valueOf(item);
        const n = (seen.get(value) || 0) + 1;
        seen.set(value, n);
        return { key: `${value}#${n}`, item, index };
    });
};
