import React from 'react';

// A button takes none of these from its th: without them the label loses the header's weight, spacing and case
const AS_HEADER = '[font-weight:inherit] [letter-spacing:inherit] [text-transform:inherit]';

/** A clickable table header that toggles the table's sort on `sortKey`; `mono` is the dense mono-uppercase label style. */
export const SortHeader = ({
    label,
    sortKey,
    sort,
    onSort,
    align = 'left',
    mono = false,
    className = '',
}) => {
    const active = sort.key === sortKey;
    const th = mono ? 'px-4 py-2.5 eyebrow' : 'px-3 py-2 font-medium';
    return (
        <th
            aria-sort={active ? (sort.dir === 'asc' ? 'ascending' : 'descending') : undefined}
            className={`${th} ${align === 'right' ? 'text-right' : 'text-left'} ${className}`}
        >
            <button
                type="button"
                onClick={() => onSort(sortKey)}
                aria-label={`Sort by ${label}`}
                className={`inline-flex items-center gap-1 ${AS_HEADER} hover:text-fg ${
                    active ? 'text-fg' : ''
                } ${align === 'right' ? 'flex-row-reverse' : ''}`}
            >
                {label}
                <span className="w-2 text-micro leading-none">
                    {active ? (sort.dir === 'asc' ? '▲' : '▼') : ''}
                </span>
            </button>
        </th>
    );
};
