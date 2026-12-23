import React, { useEffect, useState } from 'react';
import { useLatestRef } from '../../hooks/useLatestRef.js';
import { useToast } from '../../contexts/ToastContext.jsx';
import { isStalePlexCard, nestarrAPI, plexItemOf } from '../../utils/api/nestarr.js';
import { Modal } from '../../components/modals/Modal';
import { Button } from '../../components/ui/index.js';
import Spinner from '../../components/ui/Spinner.jsx';
import { MATCH_IN_PLEX } from './PlexIssueActions.jsx';
import { usePlexWrite } from './usePlexWrite.js';

const Candidate = ({ candidate, picked, onPick }) => (
    <label
        className={`flex items-center gap-3 p-3 rounded-lg border cursor-pointer transition-colors ${
            picked
                ? 'border-primary bg-primary/5'
                : 'border-border bg-surface hover:border-secondary'
        }`}
    >
        <input
            type="radio"
            name="plex-match"
            checked={picked}
            onChange={onPick}
            className="accent-primary"
        />
        {/* the spaces keep the words apart in the radio's accessible name */}
        <span className="font-medium text-fg">{candidate.name}</span>{' '}
        {candidate.year ? (
            <span className="font-mono text-dense text-fg-subtle">{candidate.year}</span>
        ) : null}{' '}
        {candidate.score != null && (
            <span className="ml-auto font-mono text-xs text-fg-subtle">
                score {candidate.score}
            </span>
        )}
    </label>
);

const FoundBy = ({ found }) =>
    found.query ? (
        <p className="text-fg-muted">
            Found in Plex by the id in the path,{' '}
            <span className="font-mono text-fg">{found.query}</span>:
        </p>
    ) : (
        <p className="text-fg-muted">
            No id in the path found a match. Plex&apos;s closest results for{' '}
            <span className="font-semibold text-fg">{found.title}</span>
            {found.year ? ` (${found.year})` : ''}:
        </p>
    );

const Found = ({ issue, found, picked, onPick }) => {
    if (found.candidates.length === 0) {
        return (
            <p className="text-fg-muted">
                Plex found nothing for <span className="font-semibold text-fg">{found.title}</span>.
                To search with other words, {MATCH_IN_PLEX}.
            </p>
        );
    }
    return (
        <>
            <FoundBy found={found} />
            <div className="mt-3 space-y-2">
                {found.candidates.map(candidate => (
                    <Candidate
                        key={candidate.guid}
                        candidate={candidate}
                        picked={candidate.guid === picked}
                        onPick={() => onPick(candidate.guid)}
                    />
                ))}
            </div>
            <div className="mt-3 font-mono text-xs text-fg-subtle break-all">{issue.path}</div>
        </>
    );
};

/** Shows what Plex offers for one unmatched film or show, then matches it to the picked result; mount one per issue. */
export const PlexMatchModal = ({ issue, onClose, onGone }) => {
    const toast = useToast();
    const latest = useLatestRef({ toast, onClose, onGone });
    const [found, setFound] = useState(null);
    const [picked, setPicked] = useState(null);
    const { instance, plex_id: plexId } = issue;

    useEffect(() => {
        const request = new AbortController();
        nestarrAPI
            .plexMatchCandidates({ instance, plex_id: plexId }, request.signal)
            .then(result => {
                if (request.signal.aborted) return;
                const { candidates } = result.data;
                // A lone result needs no picking: Confirm is still the user's
                if (candidates.length === 1) setPicked(candidates[0].guid);
                setFound(result.data);
            })
            .catch(err => {
                if (request.signal.aborted) return;
                if (isStalePlexCard(err)) {
                    latest.current.toast.info(err.message);
                    latest.current.onGone();
                    return;
                }
                const reason = err?.message ? `: ${err.message}` : '';
                latest.current.toast.error(`Failed to load Plex's matches${reason}`);
                latest.current.onClose();
            });
        return () => request.abort();
    }, [instance, plexId, latest]);

    const { execute: runMatch, isLoading: matching } = usePlexWrite(
        () => nestarrAPI.plexMatch({ ...plexItemOf(issue), guid: picked }),
        onGone
    );

    return (
        <Modal isOpen onClose={onClose} size="medium" closable={!matching}>
            <Modal.Header>Match in Plex</Modal.Header>
            <Modal.Body>
                {found ? (
                    <Found issue={issue} found={found} picked={picked} onPick={setPicked} />
                ) : (
                    <Spinner size="medium" text="Searching Plex..." center />
                )}
            </Modal.Body>
            <Modal.Footer align="right">
                <Button variant="ghost" onClick={onClose} disabled={matching}>
                    Cancel
                </Button>
                {found?.candidates.length > 0 && (
                    <Button
                        variant="primary"
                        icon="travel_explore"
                        onClick={() => runMatch()}
                        disabled={!picked || matching}
                    >
                        {matching ? 'Matching...' : 'Confirm Match'}
                    </Button>
                )}
            </Modal.Footer>
        </Modal>
    );
};
