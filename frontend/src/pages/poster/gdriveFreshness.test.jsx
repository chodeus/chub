/** The Google Drive figures follow a sync, a settings save and a folder delete, through the real API client. */
import { act, cleanup, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { apiCore } from '../../utils/api/core.js';
import { configAPI } from '../../utils/api/config.js';
import { postersAPI } from '../../utils/api/posters.js';
import { clearStreamToken } from '../../utils/api/streamAuth.js';

const toast = { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() };
vi.mock('../../contexts/ToastContext.jsx', () => ({ useToast: () => toast }));
const { AssetStats } = await import('./AssetStats.jsx');
const { default: PosterGDriveSearchPage } = await import('./PosterGDriveSearchPage.jsx');

const json = (body, status = 200) =>
    new Response(JSON.stringify(body), {
        status,
        headers: { 'content-type': 'application/json' },
    });
const ok = data => json({ success: true, data });

const EMPTY = { file_count: 0, size_bytes: 0, last_synced: null };

let drives;
let readable;
let stream;

const answer = path => {
    if (path.endsWith('/config')) drives = drives.slice(0, 1);
    // The drive stays configured: only its folder and its stored figures go.
    if (path.endsWith('/delete-local')) drives = [drives[0], { ...drives[1], ...EMPTY }];
    if (path.endsWith('/posters/stats') || path.endsWith('/gdrive/search')) {
        if (!readable) return json({ success: false, message: 'db locked' }, 500);
        return ok({ gdrive_stats: drives, sources: drives });
    }
    return ok({});
};

beforeEach(() => {
    vi.clearAllMocks();
    apiCore.clearCache();
    clearStreamToken();
    readable = true;
    stream = null;
    const full = { ...EMPTY, file_count: 10, size_bytes: 1024 ** 3 };
    drives = ['Anime', 'Movies'].map(name => ({ name, location: `/${name}`, ...full }));
    vi.stubGlobal(
        'fetch',
        vi.fn(async url => answer(new URL(url, 'http://chub').pathname))
    );
    vi.stubGlobal(
        'EventSource',
        class {
            constructor() {
                stream = this;
            }
            close() {}
        }
    );
});
afterEach(() => vi.unstubAllGlobals());

const finishSync = () => {
    drives = drives.map(drive => ({ ...drive, last_synced: new Date().toISOString() }));
};
/** Sent, and past the wait of useModuleEvents for the rest of its burst. */
const send = status =>
    act(async () => {
        const event = { event: 'status_change', module: 'sync_gdrive', status };
        stream.onmessage({ data: JSON.stringify(event) });
        await new Promise(resolve => setTimeout(resolve, 150));
    });

const openStrip = () => render(<AssetStats />);
const openPage = async () => {
    render(
        <MemoryRouter>
            <PosterGDriveSearchPage />
        </MemoryRouter>
    );
    await screen.findByRole('button', { name: 'Sync Anime' });
};

const SAVE = 'a settings save that removes one';
const saveSettings = () => configAPI.updateConfig({ sync_gdrive: {} });
const DELETE = "the delete of one's folder";
const deleteFolder = () => postersAPI.deleteGdriveLocal({ location: '/Movies' });

it.each([
    [SAVE, saveSettings, '2 GDrive sources', '1 GDrive source'],
    [DELETE, deleteFolder, '2.0 GB', '1.0 GB'],
])('the Assets strip counts again after %s', async (_label, change, before, after) => {
    openStrip();
    await screen.findByText(before);
    cleanup();

    await change();

    openStrip();
    expect(await screen.findByText(after)).toBeInTheDocument();
});

it.each([
    [SAVE, saveSettings, /^1 sources · 10 posters cached/],
    [DELETE, deleteFolder, /^2 sources · 10 posters cached/],
])('GDrive Sources counts again after %s', async (_label, change, after) => {
    await openPage();
    expect(screen.getByText(/^2 sources · 20 posters cached/)).toBeInTheDocument();
    cleanup();

    await change();

    await openPage();
    expect(screen.getByText(after)).toBeInTheDocument();
});

it('GDrive Sources shows a sync that finished since the last visit', async () => {
    await openPage();
    expect(screen.getAllByText('Not recorded')).toHaveLength(2);
    cleanup();

    finishSync();

    await openPage();
    expect(screen.queryByText('Not recorded')).toBeNull();
});

it('an open GDrive Sources page shows a sync once its run ends, and keeps its table meanwhile', async () => {
    await openPage();
    await waitFor(() => expect(stream).not.toBeNull());
    const reads = () => fetch.mock.calls.filter(([url]) => url.includes('/gdrive/search')).length;
    const before = reads();

    await send('running');
    expect(reads()).toBe(before);

    finishSync();
    let release;
    fetch.mockImplementationOnce(() => new Promise(resolve => (release = resolve)));
    await send('success');
    expect(reads()).toBe(before + 1);
    expect(screen.getByRole('button', { name: 'Sync Anime' })).toBeInTheDocument();
    await act(async () => release(answer('/gdrive/search')));

    await waitFor(() => expect(screen.queryByText('Not recorded')).toBeNull());
    expect(screen.getAllByText('Synced')).toHaveLength(2);
});

it('an open GDrive Sources page reads once for the states of every module on connect', async () => {
    await openPage();
    await waitFor(() => expect(stream).not.toBeNull());
    const reads = () => fetch.mock.calls.filter(([url]) => url.includes('/gdrive/search')).length;
    const before = reads();

    await act(async () => {
        for (const [module, status] of [
            ['nohl', 'success'],
            ['sync_gdrive', 'error'],
            ['labelarr', 'running'],
        ])
            stream.onmessage({ data: JSON.stringify({ event: 'status_change', module, status }) });
        await new Promise(resolve => setTimeout(resolve, 150));
    });

    expect(reads()).toBe(before + 1);
});

it('GDrive Sources shows a sync that ends while an earlier read is still open', async () => {
    let release;
    const early = answer('/gdrive/search');
    fetch.mockImplementation(async url => {
        const { pathname } = new URL(url, 'http://chub');
        if (release || !pathname.endsWith('/gdrive/search')) return answer(pathname);
        return new Promise(resolve => (release = resolve));
    });
    render(
        <MemoryRouter>
            <PosterGDriveSearchPage />
        </MemoryRouter>
    );
    await waitFor(() => expect(stream).not.toBeNull());

    finishSync();
    await send('success');
    await act(async () => release(early));

    expect(await screen.findAllByText('Synced')).toHaveLength(2);
});

it('an open GDrive Sources page keeps its table when a refresh fails, and says so', async () => {
    await openPage();
    await waitFor(() => expect(stream).not.toBeNull());

    readable = false;
    await send('success');

    expect(await screen.findByRole('alert')).toHaveTextContent(
        'The GDrive sources could not be refreshed. This list may be out of date.'
    );
    expect(screen.getByRole('button', { name: 'Sync Anime' })).toBeInTheDocument();
});

it('GDrive Sources says when the sources could not be loaded', async () => {
    readable = false;
    render(
        <MemoryRouter>
            <PosterGDriveSearchPage />
        </MemoryRouter>
    );

    expect(await screen.findByRole('alert')).toHaveTextContent(
        'The GDrive sources could not be loaded.'
    );
    expect(screen.queryByText('No GDrive sources configured')).toBeNull();
});

it('GDrive Sources says when no source is configured', async () => {
    drives = [];
    render(
        <MemoryRouter>
            <PosterGDriveSearchPage />
        </MemoryRouter>
    );

    expect(await screen.findByText('No GDrive sources configured')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
});
