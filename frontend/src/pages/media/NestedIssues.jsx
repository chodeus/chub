import React, { useEffect, useState } from 'react';
import { useApiMutation } from '../../hooks/useApiData.js';
import { nestarrAPI } from '../../utils/api/nestarr.js';
import { LoadingButton, ScanWarnings } from '../../components/ui/index.js';
import { formatDateTime } from '../../utils/datetime.js';
import { ManageSectionHeader } from './ManageSectionHeader.jsx';
import { FixNestedModal } from './FixNestedModal.jsx';
import { IssueTables } from './IssueTables.jsx';
import { PlexMatchModal } from './PlexMatchModal.jsx';

const SCAN_TITLE =
    'Compare ARR media against Plex, list the films, shows and artists Plex could not match, and detect nested paths';
const REFRESH_LOCK = 'Wait for Plex to answer the refresh';

/** Nestarr's last scan: unmatched, stray and nested media, with a Scan button and, per row, the Fix, Match or Refresh it can do. */
export const NestedIssues = () => {
    const [nestedIssues, setNestedIssues] = useState([]);
    const [lastScanTime, setLastScanTime] = useState(null);
    const [unmatchedEnabled, setUnmatchedEnabled] = useState(true);
    const [scanWarnings, setScanWarnings] = useState([]);
    const [fixTarget, setFixTarget] = useState(null);
    const [matchTarget, setMatchTarget] = useState(null);
    const [plexWrites, setPlexWrites] = useState(0);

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

    const dropIssue = issueId => setNestedIssues(prev => prev.filter(i => i.id !== issueId));
    const handleFixed = issueId => {
        setFixTarget(null);
        dropIssue(issueId);
    };
    const handleMatched = issueId => {
        setMatchTarget(null);
        dropIssue(issueId);
    };
    const handlers = {
        onFix: setFixTarget,
        onMatch: setMatchTarget,
        onGone: dropIssue,
        onWriting: delta => setPlexWrites(count => count + delta),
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
                    disabled={plexWrites > 0}
                    title={plexWrites > 0 ? REFRESH_LOCK : SCAN_TITLE}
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
                <IssueTables issues={nestedIssues} locked={isNestScanning} handlers={handlers} />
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
            {matchTarget && (
                <PlexMatchModal
                    key={matchTarget.id}
                    issue={matchTarget}
                    onClose={() => setMatchTarget(null)}
                    onGone={() => handleMatched(matchTarget.id)}
                />
            )}
        </section>
    );
};
