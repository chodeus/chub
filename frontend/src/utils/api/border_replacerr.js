/** Border Replacerr API. Its image endpoints are consumed directly via `<img src>`
 *  using the URL helpers below, not fetched. */

import { apiCore } from './core.js';
import { streamTokenParam } from './streamAuth.js';

const ENCODE = encodeURIComponent;

const withAuthQuery = () => {
    const params = new URLSearchParams();
    const jwt = streamTokenParam();
    if (jwt) params.set('token', jwt);
    return params.toString();
};

export const borderReplacerrAPI = {
    /** Holiday dropdown options for the preview section. */
    fetchOptions: async () => {
        return apiCore.get('/border-replacerr/preview/options', {
            useCache: false,
        });
    },

    /** Every value of a rule's match (label, genre or collection) in the libraries the rules search. */
    fetchRuleValues: async (match, options = {}) => {
        return apiCore.get(`/border-replacerr/rule-values?match=${ENCODE(match)}`, {
            useCache: true,
            cacheTTL: 10 * 60 * 1000,
            ...options,
        });
    },

    /** Generate preview composites. `holiday` is 'default', 'current', or a holiday name;
     *  `rule` (a saved rule's index, named `ruleName`) draws that rule on the film and series samples. */
    generatePreview: async ({
        count = 6,
        holiday = 'current',
        rule = null,
        ruleName = '',
    } = {}) => {
        const qs = new URLSearchParams({
            count: String(count),
            holiday,
        });
        if (rule !== null) {
            qs.set('rule', String(rule));
            qs.set('rule_name', ruleName);
        }
        // Plex rules: the server asks Plex first, which can outlast the 30s default.
        return apiCore.post(`/border-replacerr/preview?${qs.toString()}`, {}, { timeout: 120000 });
    },

    /** Preview URL for `<img src>`, carrying the short-lived stream token.
     *  Never the session JWT: a URL leaks into logs and history. */
    fileUrl: token => {
        const qs = withAuthQuery();
        return `/api/border-replacerr/preview/file/${token}.jpg${qs ? `?${qs}` : ''}`;
    },

    /** The canonical holiday preset catalogue (name, schedule, colors). */
    fetchPresets: async () => {
        return apiCore.get('/border-replacerr/presets', {
            useCache: true,
            cacheTTL: 5 * 60 * 1000,
        });
    },

    /** Bundled and user border variants for a holiday, by display name. */
    fetchBorders: async holiday => {
        return apiCore.get(`/border-replacerr/borders/${ENCODE(holiday)}`, {
            useCache: false,
        });
    },

    /** Thumbnail URL for one variant; `source` is 'bundled' or 'user'. */
    thumbnailUrl: (holiday, source, name) => {
        const qs = withAuthQuery();
        const path = `/api/border-replacerr/borders/${ENCODE(holiday)}/${ENCODE(source)}/${ENCODE(name)}.png`;
        return qs ? `${path}?${qs}` : path;
    },
};
