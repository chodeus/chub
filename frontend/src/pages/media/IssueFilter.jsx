import React from 'react';
import { ChipGroup, FilterBox } from '../../components/ui/index.js';

// The chip that shows every table: no issue type has this name
export const ALL_TYPES = '*';

/** Above the issue tables: a chip per table once there are two, and a box that filters the rows by name. */
export const IssueFilter = ({ types, type, onType, query, onQuery }) => (
    <div className="flex flex-wrap items-center gap-3 mb-3">
        {types.length > 1 && (
            <ChipGroup
                single
                size="sm"
                ariaLabel="Issue type"
                options={[
                    {
                        value: ALL_TYPES,
                        label: 'All',
                        count: types.reduce((sum, each) => sum + each.count, 0),
                    },
                    ...types,
                ]}
                isSelected={key => key === type}
                onToggle={onType}
            />
        )}
        <FilterBox
            className="ml-auto w-full sm:w-auto sm:flex-[0_1_280px]"
            value={query}
            onChange={onQuery}
            placeholder="Filter by name…"
            ariaLabel="Filter issues by name"
        />
    </div>
);
