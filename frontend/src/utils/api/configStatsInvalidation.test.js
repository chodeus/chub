// A config save can change what an instance's stats and the unmatched report say.
import { afterEach, expect, it, vi } from 'vitest';

import { apiCore } from './core';
import { configAPI } from './config';
import { instancesAPI } from './instances';
import { postersAPI } from './posters';

const json = body =>
    new Response(JSON.stringify(body), { headers: { 'content-type': 'application/json' } });

afterEach(() => {
    vi.unstubAllGlobals();
    apiCore.clearCache();
});

it('a config save makes the next instance stats read ask the server again', async () => {
    const asked = [];
    vi.stubGlobal(
        'fetch',
        vi.fn(async url => {
            asked.push(
                String(url)
                    .split('?')[0]
                    .replace(/^.*\/api/, '')
            );
            return json({ success: true, data: {} });
        })
    );
    const stats = () => instancesAPI.fetchStatistics('Music', { service_type: 'lidarr' });

    await stats();
    await stats();
    expect(asked).toEqual(['/instances/Music/stats']);

    await configAPI.updateConfig({ poster_renamerr: { instances: ['Music'] } });
    await stats();

    expect(asked).toEqual(['/instances/Music/stats', '/config', '/instances/Music/stats']);
});

it('a config save makes the next unmatched report ask the server again', async () => {
    vi.stubGlobal(
        'fetch',
        vi.fn(async () => json({ success: true, data: {} }))
    );
    await postersAPI.fetchUnmatchedDetails();
    await postersAPI.fetchUnmatchedDetails();
    expect(fetch).toHaveBeenCalledTimes(1);

    await configAPI.updateConfig({ unmatched_assets: { hidden_types: ['seasons'] } });
    await postersAPI.fetchUnmatchedDetails();

    expect(fetch).toHaveBeenCalledTimes(3);
});

it('a config save leaves other cached reads alone', async () => {
    vi.stubGlobal(
        'fetch',
        vi.fn(async () => json({ success: true, data: {} }))
    );
    await instancesAPI.fetchSupportedTypes();
    const calls = fetch.mock.calls.length;

    await configAPI.updateConfig({});
    await instancesAPI.fetchSupportedTypes();

    expect(fetch.mock.calls.length).toBe(calls + 1);
});
