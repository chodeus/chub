import { useState, useEffect, useCallback } from 'react';
import { modulesAPI } from '../utils/api/modules.js';
import { adaptModuleSchema, mergeSchemas } from '../utils/schemaAdapter.js';
import { SETTINGS_SCHEMA } from '../utils/constants/settings_schema.js';
import { withExtensionConfigModuleKeys } from '../extensions/index.js';

/**
 * Known config module keys that have Pydantic models on the backend.
 * Matches the fields in ChubConfig (backend/util/config.py).
 */
const CORE_CONFIG_MODULE_KEYS = [
    'tmdb',
    'fanart',
    'audiodb',
    'sync_gdrive',
    'poster_renamerr',
    'asset_renamerr',
    'border_replacerr',
    'upgradinatorr',
    'renameinatorr',
    'nohl',
    'labelarr',
    'health_checkarr',
    'queue_cleanarr',
    'tagarr',
    'jduparr',
    'nestarr',
    'poster_cleanarr',
    'plex_maintenance',
    'unmatched_assets',
];

// Extension config keys spliced in (src/extensions) — identity on main.
const CONFIG_MODULE_KEYS = withExtensionConfigModuleKeys(CORE_CONFIG_MODULE_KEYS);

const MODULE_SETTINGS_SCHEMA = SETTINGS_SCHEMA.filter(schema =>
    CONFIG_MODULE_KEYS.includes(schema.key)
);

/**
 * Hook that fetches module schemas from the backend and merges them
 * with the static SETTINGS_SCHEMA as a fallback.
 *
 * @returns {{ schemas: Array, loading: boolean, error: string|null }}
 */
// Sort the static fallback up-front so the initial render uses the same
// canonical order as the eventual backend merge.
const SORTED_SETTINGS_SCHEMA = (() => {
    const keyOrder = new Map(CONFIG_MODULE_KEYS.map((k, i) => [k, i]));
    return [...MODULE_SETTINGS_SCHEMA].sort((a, b) => {
        const idxA = keyOrder.get(a.key) ?? Infinity;
        const idxB = keyOrder.get(b.key) ?? Infinity;
        return idxA - idxB;
    });
})();

export function useModuleSchema() {
    const [schemas, setSchemas] = useState(SORTED_SETTINGS_SCHEMA);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState(null);

    // Core fetch logic returned as a promise so all setState happens in .then/.catch
    // callbacks (not synchronously in any effect body).
    const fetchSchemas = useCallback(
        () =>
            Promise.allSettled(
                CONFIG_MODULE_KEYS.map(key =>
                    modulesAPI
                        .getModuleSchema(key)
                        .then(res => ({ key, schema: res?.data?.schema }))
                )
            )
                .then(results => {
                    const backendSchemas = results
                        .filter(r => r.status === 'fulfilled' && r.value.schema)
                        .map(r => adaptModuleSchema(r.value.key, r.value.schema));

                    // Re-sort to match CONFIG_MODULE_KEYS order (Promise.allSettled
                    // resolves in arbitrary order which causes modules to jump around)
                    const keyOrder = new Map(CONFIG_MODULE_KEYS.map((k, i) => [k, i]));
                    backendSchemas.sort((a, b) => {
                        const idxA = keyOrder.get(a.key) ?? Infinity;
                        const idxB = keyOrder.get(b.key) ?? Infinity;
                        return idxA - idxB;
                    });

                    if (backendSchemas.length > 0) {
                        setSchemas(
                            mergeSchemas(backendSchemas, MODULE_SETTINGS_SCHEMA, CONFIG_MODULE_KEYS)
                        );
                    }
                    // If all fetches failed, we keep the static fallback
                })
                .catch(e => {
                    setError(e.message);
                    // Keep static schemas as fallback
                })
                .finally(() => {
                    setLoading(false);
                }),
        []
    );

    useEffect(() => {
        fetchSchemas();
    }, [fetchSchemas]);

    return { schemas, loading, error, refetch: fetchSchemas };
}
