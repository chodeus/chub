import React from 'react';
import PropTypes from 'prop-types';

/** A scan's skipped-check lines in a live region that stays mounted, so new lines are announced. */
export const ScanWarnings = ({ warnings, className = '' }) => (
    // empty:absolute keeps the empty region out of flex gaps and margins.
    <div role="status" className={`empty:absolute ${className}`}>
        {warnings?.length > 0 && (
            <div className="p-3 rounded-lg bg-warning/10 border border-warning/20 text-sm text-fg-muted break-words">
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
        )}
    </div>
);

ScanWarnings.propTypes = {
    warnings: PropTypes.arrayOf(PropTypes.string),
    className: PropTypes.string,
};
