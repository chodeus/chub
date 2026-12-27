/**
 * A saved backup keeps the server's own file name, so Restore (.zip only) lists it.
 */
import { downloadBlob } from '../download.js';
import { systemAPI } from './system.js';

vi.mock('../download.js', async original => ({ ...(await original()), downloadBlob: vi.fn() }));

afterEach(() => vi.unstubAllGlobals());

it.each([
    [
        'the name the server gives',
        { 'Content-Disposition': 'attachment; filename="chub-backup-20261227.zip"' },
        'chub-backup-20261227.zip',
    ],
    ['a default name when the server gives none', {}, 'chub-backup.zip'],
])('saves a backup under %s', async (_label, headers, name) => {
    vi.stubGlobal(
        'fetch',
        vi.fn(async () => new Response('zip', { headers }))
    );

    await systemAPI.downloadBackup();

    expect(downloadBlob).toHaveBeenLastCalledWith(expect.any(Blob), name);
});
