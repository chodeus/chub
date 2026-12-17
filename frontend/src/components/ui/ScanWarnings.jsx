import React from 'react';
import PropTypes from 'prop-types';

/** A scan's skipped-check lines in one announced warning box; nothing when there are none. */
export const ScanWarnings = ({ warnings, className = '' }) => {
    if (!warnings?.length) return null;
    return (
        <div
            role="status"
            className={`p-3 rounded-lg bg-warning/10 border border-warning/20 text-sm text-fg-muted ${className}`}
        >
            {warnings.map(warning => (
                <div key={warning}>
                    <span
                        aria-hidden="true"
                        className="material-symbols-outlined text-warning align-middle mr-1 text-base"
                    >
                        warning
                    </span>
                    {warning}
                </div>
            ))}
        </div>
    );
};

ScanWarnings.propTypes = {
    warnings: PropTypes.arrayOf(PropTypes.string),
    className: PropTypes.string,
};
