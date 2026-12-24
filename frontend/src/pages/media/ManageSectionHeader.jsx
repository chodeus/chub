import React from 'react';

/** Mock-styled section header: a coloured glyph, a Space-Grotesk h2, an
 *  optional mono count pill, then the caller's children (they place themselves, e.g. ml-auto). */
export const ManageSectionHeader = ({ icon, iconClass, title, count, countClass, children }) => (
    <div className="flex items-center flex-wrap gap-2.5 mb-3">
        <span className={`material-symbols-outlined text-[18px] ${iconClass}`} aria-hidden="true">
            {icon}
        </span>
        <h2 className="font-display text-heading font-semibold text-fg m-0">{title}</h2>
        {count != null && (
            <span
                className={`font-mono text-meta font-semibold px-2.5 py-0.5 rounded-full ${countClass}`}
            >
                {count}
            </span>
        )}
        {children}
    </div>
);
