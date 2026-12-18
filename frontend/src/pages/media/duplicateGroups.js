/** A duplicate group's or folder collision's stable key: the rows it holds. */
export const dupKey = dup => String(dup.id ?? dup.ids ?? dup.normalized_title);

/** The media_cache row ids a duplicate group or folder collision holds. */
export const dupIds = dup => (dup.ids || '').split(',').map(Number).filter(Boolean);
