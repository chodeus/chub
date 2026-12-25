import { apiCore } from './core.js';

export const queueAPI = {
    /** Every stuck download, judged live: the server reads each one's files from its *arr. */
    getStuck: () => apiCore.get('/queue/stuck', { useCache: false, timeout: 300000 }),
};
