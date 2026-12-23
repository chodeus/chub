import React from 'react';

/** A small text box with a search icon; `onChange` gets the text as the user types. */
export const FilterBox = ({ value, onChange, placeholder, ariaLabel, className = '' }) => (
    <div
        className={`flex items-center gap-2 h-9 px-3 rounded-lg bg-surface border border-border focus-within:border-primary ${className}`}
    >
        <span className="material-symbols-outlined text-base text-fg-subtle" aria-hidden="true">
            search
        </span>
        <input
            type="text"
            value={value}
            onChange={e => onChange(e.target.value)}
            placeholder={placeholder}
            aria-label={ariaLabel}
            className="flex-1 min-w-0 bg-transparent border-0 outline-none text-dense text-fg placeholder:text-fg-subtle"
        />
    </div>
);
