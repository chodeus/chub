import React from 'react';
import { Button, LoadingButton } from '../../components/ui/index.js';
import { nestarrAPI, plexItemOf } from '../../utils/api/nestarr.js';
import { usePlexWrite } from './usePlexWrite.js';

// A scan's answer replaces the list: a card removed meanwhile would come back
export const SCAN_LOCK = 'Wait for the scan to finish';
// Menu names as Plex Web shows them
export const MATCH_IN_PLEX = 'choose Match… from its ⋯ menu in Plex';

/** Opens the Match dialog for a film or show Plex left unmatched. */
export const MatchAction = ({ issue, locked, onMatch }) => (
    <Button
        variant="surface"
        size="small"
        icon="travel_explore"
        disabled={locked}
        title={locked ? SCAN_LOCK : undefined}
        onClick={() => onMatch(issue)}
    >
        Match
    </Button>
);

/** Asks Plex to refresh an item it holds under a MusicBrainz id only; the card goes once that completes the match. */
export const RefreshAction = ({ issue, locked, onGone, onWriting }) => {
    const { execute, isLoading } = usePlexWrite(
        () => nestarrAPI.plexRefresh(plexItemOf(issue)),
        () => onGone(issue.id)
    );
    // The page holds Scan meanwhile: its answer would bring a card completed here back
    const refresh = () => {
        onWriting(1);
        execute().finally(() => onWriting(-1));
    };
    return (
        <LoadingButton
            loading={isLoading}
            loadingText="Refreshing..."
            variant="surface"
            size="small"
            icon="refresh"
            disabled={locked}
            title={locked ? SCAN_LOCK : undefined}
            onClick={refresh}
        >
            Refresh
        </LoadingButton>
    );
};
