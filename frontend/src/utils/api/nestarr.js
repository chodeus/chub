/** Nestarr API: detects unmatched and wrongly-nested media, and moves it back.
 *  Unmatched comparison is opt-in per library mapping. */

import { apiCore } from './core.js';

// The server waits up to 15 s for Plex to show a match or a refresh
const PLEX_WRITE = { timeout: 60000 };
const STALE_CARD = new Set(['PLEX_ALREADY_MATCHED', 'PLEX_ITEM_GONE']);

/** True for a refusal that means the card no longer describes the item in Plex. */
export const isStalePlexCard = err => STALE_CARD.has(err?.data?.error_code);

/** The body the Plex routes take for a card's item. */
export const plexItemOf = issue => ({ instance: issue.instance, plex_id: issue.plex_id });

export const nestarrAPI = {
    /** Last run's cached results; persists across page navigations. */
    getResults: signal => apiCore.get('/nestarr/results', { useCache: false, signal }),

    /** Scan every instance; the unmatched check re-walks the mapped Plex libraries first. */
    scan: () => apiCore.post('/nestarr/scan', {}, { timeout: 300000 }),

    /** Dry-run a fix: current/target paths and rename info. Same params as `fix`. */
    preview: (params, signal) => apiCore.post('/nestarr/preview', params, { signal }),

    /** Move a nested item to its correct path. Takes instance_type, instance_name,
     *  media_id and target_path. */
    fix: params => apiCore.post('/nestarr/fix', params),

    /** What Plex offers for an unmatched film or show: `query` is the path id that found it, if one did. */
    plexMatchCandidates: (params, signal) =>
        apiCore.post('/nestarr/plex-match/candidates', params, { signal }),

    /** Match the item to one offered `guid`; answers once Plex shows it matched. */
    plexMatch: params => apiCore.post('/nestarr/plex-match', params, PLEX_WRITE),

    /** Refresh an item Plex holds under a MusicBrainz id only; `data.resolved` tells whether that completed its match. */
    plexRefresh: params => apiCore.post('/nestarr/plex-refresh', params, PLEX_WRITE),
};
