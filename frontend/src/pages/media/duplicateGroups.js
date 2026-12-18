/** A duplicate group's or folder collision's stable key: the rows it holds. */
export const dupKey = dup => String(dup.id ?? dup.ids ?? dup.normalized_title);

/** The media_cache row ids a duplicate group or folder collision holds. */
export const dupIds = dup => (dup.ids || '').split(',').map(Number).filter(Boolean);

/** The distinct *arr instance names a group's copies sit in. */
export const instanceNames = dup =>
    [...new Set((dup.instances || '').split(',').map(s => s.trim()))].filter(Boolean);
