import React, { useEffect, useState } from 'react';
import { useApiMutation } from '../../hooks/useApiData.js';
import { nestarrAPI } from '../../utils/api/nestarr.js';
import { Button, LoadingButton, ScanWarnings } from '../../components/ui/index.js';
import { formatDateTime } from '../../utils/datetime.js';
import { ManageSectionHeader } from './ManageSectionHeader.jsx';
import { FixNestedModal } from './FixNestedModal.jsx';

const WARNING = { color: 'text-warning', bg: 'bg-warning/10' };
const ERROR = { color: 'text-error', bg: 'bg-error/10' };

const ISSUE_BADGES = {
    arr_not_in_plex: { label: 'Not in Plex', ...WARNING },
    plex_not_in_arr: { label: 'Not in ARR', color: 'text-info', bg: 'bg-info/10' },
    unmatched_in_plex: { label: 'Unmatched in Plex', ...ERROR },
    stray_folder: { label: 'Stray Folder', ...ERROR },
    stray_file: { label: 'Stray File', ...ERROR },
    extra_video_in_folder: { label: 'Extra Video Files', ...ERROR },
    missing_file: { label: 'Missing Files', ...ERROR },
};
const UNMATCHED = new Set(['arr_not_in_plex', 'plex_not_in_arr']);
const FILESYSTEM = new Set(['stray_folder', 'stray_file', 'extra_video_in_folder', 'missing_file']);
// Menu names as Plex Web shows them
const MATCH_IN_PLEX = 'choose Match… from its ⋯ menu in Plex';
const PLEX_VIDEO_HINT = `Plex found no match: ${MATCH_IN_PLEX}. An id such as tmdb-12345 works as the title under Search Options.`;
const PLEX_ARTIST_HINT = `Plex found no artist of this name: check the album artist tag on the files in this folder, or ${MATCH_IN_PLEX}.`;

/** An issue's kind (unmatched, filesystem, nested or other) and its badge. */
const describeIssue = issue => {
    if (issue.type === 'unmatched_in_plex') {
        return { kind: 'plexUnmatched', badge: ISSUE_BADGES[issue.type] };
    }
    if (UNMATCHED.has(issue.type)) return { kind: 'unmatched', badge: ISSUE_BADGES[issue.type] };
    if (FILESYSTEM.has(issue.type)) return { kind: 'filesystem', badge: ISSUE_BADGES[issue.type] };
    if (issue.suggested_action === 'move' && issue.suggested_path) {
        return { kind: 'nested', badge: { label: 'Nested Folder', ...WARNING } };
    }
    const label = issue.type.replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase());
    return { kind: 'other', badge: { label, ...ERROR } };
};

const IssueTitle = ({ name, year }) => (
    <div className="flex items-baseline gap-2">
        <span className="font-display text-base font-semibold text-fg">{name}</span>
        {year ? <span className="font-mono text-dense text-fg-subtle">{year}</span> : null}
    </div>
);

const UnmatchedBody = ({ issue }) => (
    <>
        <IssueTitle name={issue.name} year={issue.year} />
        {issue.path && (
            <div className="mt-1 font-mono text-xs text-fg-subtle break-all" title={issue.path}>
                {issue.path}
            </div>
        )}
    </>
);

const PlexUnmatchedBody = ({ issue }) => (
    <>
        <UnmatchedBody issue={issue} />
        <div className="mt-1.5 font-mono text-xs leading-relaxed text-error/80 break-words">
            {issue.media_type === 'artist' ? PLEX_ARTIST_HINT : PLEX_VIDEO_HINT}
        </div>
    </>
);

const FilesystemBody = ({ issue }) => (
    <>
        <IssueTitle name={issue.name} year={issue.year} />
        <div className="mt-1 font-mono text-xs text-fg-subtle break-all" title={issue.path}>
            {issue.path}
        </div>
        {issue.video_files?.length > 0 && (
            <div className="mt-1.5 font-mono text-xs leading-relaxed text-error/80 break-words">
                Not recorded by {issue.instance}: {issue.video_files.join(' · ')}
            </div>
        )}
        {issue.missing_files?.length > 0 && (
            <div className="mt-1.5 font-mono text-xs leading-relaxed text-error/80 break-words">
                Recorded but not on disk: {issue.missing_files.join(' · ')}
            </div>
        )}
    </>
);

const NestedBody = ({ issue }) => (
    <>
        <IssueTitle name={issue.nested?.title} year={issue.nested?.year} />
        <div className="mt-1 font-mono text-xs text-fg-subtle break-all">{issue.path}</div>
        <div className="mt-1.5 font-mono text-xs leading-relaxed text-warning/80 break-words">
            Nested inside {issue.parent?.title}
            {issue.parent?.year ? ` (${issue.parent.year})` : ''} — flatten so the *arr can detect
            it.
        </div>
    </>
);

const BODIES = {
    unmatched: UnmatchedBody,
    plexUnmatched: PlexUnmatchedBody,
    filesystem: FilesystemBody,
};

const NestedIssueCard = ({ issue, onFix }) => {
    const { kind, badge } = describeIssue(issue);
    const Body = BODIES[kind] || NestedBody;
    return (
        <section className="rounded-xl bg-surface border border-border p-[15px] transition-colors hover:border-border-light">
            <div className="flex items-center flex-wrap gap-2.5 mb-2.5">
                <span
                    className={`font-mono text-micro font-semibold px-2.5 py-[3px] rounded-md ${badge.bg} ${badge.color}`}
                >
                    {badge.label}
                </span>
                <span className="font-mono text-meta text-fg-subtle">{issue.instance}</span>
                {issue.library_name && (
                    <span className="font-mono text-meta text-fg-subtle">{issue.library_name}</span>
                )}
                {kind === 'nested' && (
                    <div className="ml-auto flex gap-1.5">
                        <Button
                            variant="surface"
                            size="small"
                            icon="drive_file_move"
                            disabled={!onFix}
                            title={onFix ? undefined : 'Wait for the scan to finish'}
                            onClick={() => onFix(issue)}
                        >
                            Fix
                        </Button>
                    </div>
                )}
            </div>
            <Body issue={issue} />
        </section>
    );
};

/** Nestarr's last scan: unmatched, stray and nested media, with a Scan button and a Fix on each nested folder it can move. */
export const NestedIssues = () => {
    const [nestedIssues, setNestedIssues] = useState([]);
    const [lastScanTime, setLastScanTime] = useState(null);
    const [unmatchedEnabled, setUnmatchedEnabled] = useState(true);
    const [scanWarnings, setScanWarnings] = useState([]);
    const [fixTarget, setFixTarget] = useState(null);

    const { execute: runNestedScan, isLoading: isNestScanning } = useApiMutation(
        async () => {
            const result = await nestarrAPI.scan();
            setNestedIssues(result?.data?.issues || []);
            setLastScanTime(result?.data?.scanned_at || null);
            setUnmatchedEnabled(result?.data?.unmatched_enabled !== false);
            setScanWarnings(result?.data?.warnings || []);
            return result;
        },
        { successMessage: 'Nested media scan complete' }
    );

    useEffect(() => {
        const request = new AbortController();
        nestarrAPI
            .getResults(request.signal)
            .then(result => {
                const data = result?.data;
                if (data?.issues?.length > 0) {
                    setNestedIssues(data.issues);
                    setLastScanTime(data.scanned_at || null);
                }
                if (data) {
                    setUnmatchedEnabled(data.unmatched_enabled !== false);
                    setScanWarnings(data.warnings || []);
                }
            })
            .catch(() => {});
        return () => request.abort();
    }, []);

    const handleFixed = issueId => {
        setFixTarget(null);
        setNestedIssues(prev => prev.filter(i => i.id !== issueId));
    };

    return (
        <section className="mt-9">
            <ManageSectionHeader
                icon="account_tree"
                iconClass="text-warning"
                title="Unmatched & Nested Media"
            >
                {nestedIssues.length > 0 && (
                    <span className="font-mono text-xs text-warning">
                        ({nestedIssues.length} issue{nestedIssues.length !== 1 ? 's' : ''})
                    </span>
                )}
                <LoadingButton
                    loading={isNestScanning}
                    loadingText="Scanning..."
                    variant="surface"
                    size="small"
                    icon="radar"
                    onClick={() => runNestedScan()}
                    title="Compare ARR media against Plex, list the films, shows and artists Plex could not match, and detect nested paths"
                >
                    Scan
                </LoadingButton>
                {lastScanTime && (
                    <span className="ml-auto font-mono text-meta text-fg-subtle">
                        Last scan: {formatDateTime(lastScanTime)}
                    </span>
                )}
            </ManageSectionHeader>
            {!unmatchedEnabled && (
                <div className="mb-3 p-3 rounded-lg bg-info/10 border border-info/20 text-sm text-fg-muted">
                    <span className="material-symbols-outlined text-info align-middle mr-1 text-base">
                        info
                    </span>
                    Unmatched ARR ↔ Plex detection is off. Add{' '}
                    <a className="text-accent hover:underline" href="/settings/modules">
                        library mappings in Nestarr settings
                    </a>{' '}
                    to enable it. The Plex unmatched list, nested and stray-file detection still
                    run.
                </div>
            )}
            <ScanWarnings warnings={scanWarnings} className="mb-3" />
            {nestedIssues.length > 0 ? (
                <div className="grid gap-2">
                    {nestedIssues.map(issue => (
                        <NestedIssueCard
                            key={issue.id}
                            issue={issue}
                            // A scan's answer replaces the list: a move made meanwhile would come back
                            onFix={isNestScanning ? null : setFixTarget}
                        />
                    ))}
                </div>
            ) : (
                <p className="text-sm text-fg-muted">
                    Click Scan to compare ARR media against Plex, list the films, shows and artists
                    Plex could not match, and detect nested media paths.
                </p>
            )}
            {fixTarget && (
                <FixNestedModal
                    key={fixTarget.id}
                    issue={fixTarget}
                    onClose={() => setFixTarget(null)}
                    onFixed={() => handleFixed(fixTarget.id)}
                />
            )}
        </section>
    );
};
