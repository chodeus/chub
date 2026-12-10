import React, { useCallback, useMemo, useState } from 'react';
import { useApiData } from '../../hooks/useApiData.js';
import { postersAPI } from '../../utils/api/posters.js';

const SHOWN = 30;

/** Posters narrower than the chosen width, from the sizes each full run reads. */
const LowResolutionPosters = () => {
    // 1000px is the backend's default minimum width.
    const [threshold, setThreshold] = useState(1000);
    const { data } = useApiData({
        apiFunction: useCallback(
            () => postersAPI.fetchLowResolutionPosters(threshold, 100),
            [threshold]
        ),
        options: { showErrorToast: false },
        dependencies: [threshold],
    });
    const posters = useMemo(() => data?.data?.items || [], [data]);

    return (
        <section>
            <h2 className="font-display text-heading font-semibold text-fg mb-3 flex items-center gap-2.5">
                <span
                    className="material-symbols-outlined text-[18px] text-warning"
                    aria-hidden="true"
                >
                    photo_size_select_small
                </span>
                Low-resolution posters
            </h2>
            <div className="flex flex-wrap items-center gap-3 mb-3">
                <label className="flex items-center gap-2 text-sm text-fg-muted">
                    Below
                    <input
                        type="number"
                        min={100}
                        step={100}
                        value={threshold}
                        onChange={e => setThreshold(Math.max(100, Number(e.target.value) || 100))}
                        className="w-20 p-1.5 bg-input border border-border rounded-md text-fg text-sm"
                    />
                    px wide
                </label>
            </div>
            {posters.length === 0 ? (
                <p className="text-sm text-fg-muted">
                    None found at this threshold. Each full Poster Renamerr run reads the sizes of
                    new or changed posters.
                </p>
            ) : (
                <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-2">
                    {posters.slice(0, SHOWN).map(p => (
                        <div
                            key={p.id}
                            className="flex items-center gap-2 p-2 rounded-lg bg-surface border border-border text-sm"
                            title={p.file || p.folder}
                        >
                            <span className="material-symbols-outlined text-warning text-base">
                                warning
                            </span>
                            <span className="flex-1 min-w-0 truncate text-fg">
                                {p.title || p.file || `#${p.id}`}
                            </span>
                            <span className="text-xs text-fg-subtle">
                                {p.width ? `${p.width}px` : '—'}
                            </span>
                        </div>
                    ))}
                    {posters.length > SHOWN && (
                        <p className="col-span-full text-xs text-fg-subtle mt-1">
                            …and {posters.length - SHOWN} more.
                        </p>
                    )}
                </div>
            )}
        </section>
    );
};

export default LowResolutionPosters;
