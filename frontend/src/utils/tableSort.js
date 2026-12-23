/** Rows sorted by `accessors[sort.key]`; empty values go last in both directions, and a null key keeps the incoming order. */
export const sortRows = (rows, sort, accessors) => {
    const get = sort.key && accessors[sort.key];
    if (!get) return rows;
    const dir = sort.dir === 'desc' ? -1 : 1;
    return rows
        .map((row, i) => [row, i])
        .sort(([a, ai], [b, bi]) => {
            const av = get(a);
            const bv = get(b);
            const aEmpty = av == null || av === '';
            const bEmpty = bv == null || bv === '';
            if (aEmpty && bEmpty) return ai - bi;
            if (aEmpty) return 1;
            if (bEmpty) return -1;
            let cmp;
            if (typeof av === 'number' && typeof bv === 'number') cmp = av - bv;
            else cmp = String(av).localeCompare(String(bv), undefined, { numeric: true });
            return cmp === 0 ? ai - bi : cmp * dir;
        })
        .map(([row]) => row);
};

/** Toggle helper: click the active column to flip direction, else sort it ascending. */
export const nextSort = (sort, key) =>
    sort.key === key ? { key, dir: sort.dir === 'asc' ? 'desc' : 'asc' } : { key, dir: 'asc' };
