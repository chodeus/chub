import React, { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router';

import { cl2kMakerAPI } from '../../utils/api/cl2k_maker.js';
import { LoadingButton } from '../../components/ui/index.js';
import Spinner from '../../components/ui/Spinner.jsx';
import { cl2kLogoBaseline, logoBoxPct } from './cl2kGeometry.js';

// Per-picker artwork sources (Option A: a segmented row in each picker header).
// 'upload' swaps the grid for that picker's custom-upload control.
export const ART_SOURCES = [
    { key: 'tmdb', label: 'TMDB', icon: 'movie' },
    { key: 'fanart', label: 'fanart', icon: 'palette' },
    { key: 'plex', label: 'Plex', icon: 'live_tv' },
    { key: 'upload', label: 'Upload', icon: 'upload' },
];

// Adds 'gdrive' for the two pickers that take a FINISHED poster: the Poster tab's
// backdrop and the Logo Asset extract.
export const BACKDROP_SOURCES = [
    ...ART_SOURCES,
    { key: 'gdrive', label: 'GDrive', icon: 'cloud_sync' },
];

// 'gdrive' here browses synced `- logo` assets. A drive outside every source_dir is
// indexed search_only=1: pickable, never a poster-match candidate.
export const LOGO_SOURCES = [
    ...ART_SOURCES,
    { key: 'gdrive', label: 'GDrive', icon: 'cloud_sync' },
];

export const SourceSelector = ({ value, onChange, sources = ART_SOURCES }) => (
    <div className="flex items-center gap-1 flex-wrap">
        {sources.map(s => (
            <button
                key={s.key}
                type="button"
                onClick={() => onChange(s.key)}
                className={`inline-flex items-center gap-1 px-2 py-1 text-xs rounded-md border ${
                    value === s.key
                        ? 'bg-primary text-on-color border-primary'
                        : 'bg-surface text-fg-muted border-border hover:border-primary'
                }`}
                title={s.label}
            >
                <span className="material-symbols-outlined text-sm">{s.icon}</span>
                {s.label}
            </button>
        ))}
    </div>
);

// Live logo over the logo-less base, moved without a server render. `logo` = { dataUrl,
// width, height, boxW, boxH, maxWidth }; `kind` picks the baseline.
export const LogoOverlay = ({ logo, scale, yOffset, kind }) => {
    if (!logo?.dataUrl) return null;
    const box = logoBoxPct({
        natW: logo.width,
        natH: logo.height,
        boxW: logo.boxW,
        boxH: logo.boxH,
        maxWidth: logo.maxWidth,
        scale,
        yOffset,
        baseline: cl2kLogoBaseline(kind),
    });
    if (!box) return null;
    return (
        <img
            src={logo.dataUrl}
            alt=""
            aria-hidden="true"
            style={{
                position: 'absolute',
                left: `${box.left}%`,
                top: `${box.top}%`,
                width: `${box.width}%`,
                height: `${box.height}%`,
                objectFit: 'fill',
                pointerEvents: 'none',
            }}
        />
    );
};

// Dim + spinner over a stale preview while its replacement renders. Inline styles: must
// not depend on utility classes.
export const PreviewRefreshing = ({ active }) => {
    if (!active) return null;
    return (
        <div
            style={{
                position: 'absolute',
                inset: 0,
                background: 'rgba(0, 0, 0, 0.35)',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                pointerEvents: 'none',
            }}
            aria-hidden="true"
        >
            <Spinner size="small" />
        </div>
    );
};

// The two save-medium toggles, ON by default only when the config routes something
// there. Defaults wait for `uploadStatus` and never clobber a user toggle.
export const useSaveTargets = uploadStatus => {
    const [saveLocal, setSaveLocal] = useState(true);
    const [uploadGdrive, setUploadGdrive] = useState(false);
    const initRef = useRef(false);
    useEffect(() => {
        if (!uploadStatus || initRef.current) return;
        initRef.current = true;
        setSaveLocal(!!uploadStatus.local_configured);
        setUploadGdrive(!!uploadStatus.gdrive_configured && uploadStatus.token_ok !== false);
    }, [uploadStatus]);
    const noTarget = !saveLocal && !uploadGdrive;
    return {
        saveLocal,
        setSaveLocal,
        uploadGdrive,
        setUploadGdrive,
        uploadStatus,
        noTarget,
        // Request fields the backend reads (independent of how the UI is wired).
        fields: { save_local: saveLocal, upload_gdrive: uploadGdrive },
    };
};

// Which save MEDIUMS this generation uses; one with nothing routed is disabled. Both
// off is valid (download only).
export const SaveTargets = ({ targets }) => {
    const { saveLocal, setSaveLocal, uploadGdrive, setUploadGdrive, uploadStatus, noTarget } =
        targets;
    const localConfigured = !!uploadStatus?.local_configured;
    const gdriveConfigured = !!uploadStatus?.gdrive_configured;
    const tokenOk = uploadStatus?.token_ok !== false;
    return (
        <div className="border-t border-border-light pt-2 mt-1 flex flex-col gap-1">
            <span className="text-xs font-medium text-fg-muted">Save to</span>
            <div className="flex flex-wrap items-center gap-x-5 gap-y-1">
                <label
                    className={`flex items-center gap-2 text-sm text-fg ${
                        localConfigured ? '' : 'opacity-60'
                    }`}
                >
                    <input
                        type="checkbox"
                        checked={saveLocal}
                        disabled={!localConfigured}
                        onChange={e => setSaveLocal(e.target.checked)}
                    />
                    Local folders
                </label>
                <label
                    className={`flex items-center gap-2 text-sm text-fg ${
                        gdriveConfigured ? '' : 'opacity-60'
                    }`}
                >
                    <input
                        type="checkbox"
                        checked={uploadGdrive}
                        disabled={!gdriveConfigured}
                        onChange={e => setUploadGdrive(e.target.checked)}
                    />
                    Google Drive
                </label>
            </div>
            {!localConfigured && !gdriveConfigured && (
                <p className="text-xs text-fg-subtle">
                    No save locations routed — every generation stays downloadable here. Add folders
                    or Drives under{' '}
                    <Link to="/settings/modules/cl2k_maker" className="text-fg underline">
                        Module Settings
                    </Link>
                    .
                </p>
            )}
            {!gdriveConfigured && localConfigured && (
                <p className="text-xs text-fg-subtle">
                    Add a Drive upload under{' '}
                    <Link to="/settings/modules/cl2k_maker" className="text-fg underline">
                        Module Settings
                    </Link>{' '}
                    to enable Drive upload.
                </p>
            )}
            {uploadGdrive && gdriveConfigured && !tokenOk && (
                <p className="text-xs text-warning">
                    No usable Sync GDrive OAuth token — the Drive upload will fail (the poster still
                    saves locally if that box is ticked).
                </p>
            )}
            {noTarget && (
                <p className="text-xs text-fg-subtle">
                    Nothing selected — this generation won&apos;t be auto-saved, just downloadable.
                </p>
            )}
        </div>
    );
};

// Accordion for the right-column panels; `dot` marks an active flag. Pass `open` +
// `onToggle` to control it, otherwise it keeps its own state.
export const StudioAccordion = ({
    title,
    count,
    dot = false,
    defaultOpen = false,
    open: openProp,
    onToggle,
    children,
}) => {
    const [openState, setOpenState] = useState(defaultOpen);
    const controlled = openProp !== undefined;
    const open = controlled ? openProp : openState;
    const toggle = () => (controlled ? onToggle?.() : setOpenState(o => !o));
    return (
        <div>
            <div className="h-px bg-border" />
            <button
                type="button"
                onClick={toggle}
                className="flex w-full items-center gap-2.5 px-2 -mx-2 py-2 rounded-md hover:bg-row-hover transition-colors"
            >
                <span
                    className={`material-symbols-outlined text-base text-fg-subtle transition-transform ${
                        open ? 'rotate-90' : ''
                    }`}
                >
                    chevron_right
                </span>
                <span className="flex-1 text-left eyebrow">{title}</span>
                {dot && <span className="w-1.5 h-1.5 rounded-full bg-accent" />}
                {count != null && (
                    <span className="font-mono text-micro text-fg-subtle">{count}</span>
                )}
            </button>
            {open && <div className="pt-3">{children}</div>}
        </div>
    );
};

// A labelled section header for the always-visible studio control groups.
export const StudioGroupLabel = ({ children }) => <span className="eyebrow">{children}</span>;

// 'season' = the Season-number input; 'bulk' = the Generate seasons row; undefined =
// the whole card.
export const SeasonControls = ({
    seasonNumber,
    setSeasonNumber,
    bulkSeasons,
    setBulkSeasons,
    onBulkSeasons,
    bulkProgress,
    busy,
    variant,
}) => {
    const showSeason = variant !== 'bulk';
    const showBulk = variant !== 'season';
    const cardCls = variant
        ? 'flex flex-col gap-3'
        : 'bg-surface border border-border rounded-lg p-3 flex flex-col gap-3';
    return (
        <div className={cardCls}>
            {!variant && <h3 className="text-sm font-medium text-fg">Season variant</h3>}
            {showSeason && (
                <label className="flex items-center gap-2 text-sm text-fg-muted">
                    <span className="w-28">Season number</span>
                    <input
                        type="number"
                        min="0"
                        value={seasonNumber}
                        onChange={e => setSeasonNumber(e.target.value)}
                        placeholder="blank = show poster, 0 = Specials"
                        className="flex-1 bg-surface border border-border rounded px-2 py-1 text-sm text-fg"
                    />
                </label>
            )}
            {showBulk && (
                <>
                    <div className="flex items-center gap-2">
                        <input
                            type="text"
                            value={bulkSeasons}
                            onChange={e => setBulkSeasons(e.target.value)}
                            placeholder="Generate all: 1,2,3"
                            className="flex-1 bg-surface border border-border rounded px-2 py-1 text-sm text-fg"
                        />
                        <LoadingButton
                            onClick={onBulkSeasons}
                            loading={busy}
                            variant="secondary"
                            icon="grid_view"
                            size="small"
                        >
                            Generate seasons
                        </LoadingButton>
                        {busy && bulkProgress && (
                            <span className="text-xs text-fg-muted tabular-nums whitespace-nowrap">
                                {bulkProgress}
                            </span>
                        )}
                    </div>
                    <p className="text-xs text-fg-subtle">
                        Each season reuses the backdrop &amp; logo from the poster you built above;
                        only the season number changes. Runs in the background — the count updates
                        as each season is saved.
                    </p>
                </>
            )}
        </div>
    );
};

// A generated file reaches Plex/Kometa only once Asset Renamerr runs, and only if the
// maker's output_dir is one of Poster Renamerr's source_dirs.
export const AssetWorkflowHint = () => (
    <p className="text-xs text-fg-subtle">
        Applies on the next Asset Renamerr run — the CL2K output directory must be one of Poster
        Renamerr&apos;s source dirs for the file to be scanned.
    </p>
);

// Body only — call sites wrap this in the "Recently generated" StudioAccordion,
// which owns the collapse and mounts children only while open (loading stays lazy).
export const HistorySection = ({ toast }) => {
    const [items, setItems] = useState(null);
    const [loading, setLoading] = useState(true);

    useEffect(() => {
        let cancelled = false;
        // Collapsing the accordion unmounts this, so the fetch is dropped rather
        // than left running; `cancelled` keeps the abort rejection silent.
        const aborter = new AbortController();
        (async () => {
            try {
                const resp = await cl2kMakerAPI.generated(50, { signal: aborter.signal });
                if (!cancelled) setItems(resp?.data?.items || []);
            } catch (err) {
                if (!cancelled) toast.error(err.message || 'Failed to load history');
            } finally {
                if (!cancelled) setLoading(false);
            }
        })();
        return () => {
            cancelled = true;
            aborter.abort();
        };
    }, [toast]);

    if (loading) return <Spinner size="small" text="Loading…" className="text-sm" />;
    if (!items || items.length === 0)
        return <div className="text-xs text-fg-subtle">Nothing generated yet.</div>;
    return (
        <ul className="divide-y divide-border text-sm">
            {items.map((it, idx) => (
                <li
                    key={`${it.file || idx}`}
                    className="py-2 flex items-center justify-between gap-3"
                >
                    <span className="text-fg truncate">
                        {it.title || it.file}
                        {it.season_number != null && (
                            <span className="text-fg-subtle"> · S{it.season_number}</span>
                        )}
                    </span>
                    <span className="text-xs text-fg-subtle shrink-0">
                        {it.kind} · logo: {it.logo_source || '—'}
                    </span>
                </li>
            ))}
        </ul>
    );
};
