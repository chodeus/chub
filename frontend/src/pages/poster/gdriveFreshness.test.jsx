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

let drives;
let readable;
let stream;

const answer = path => {
    if (path.endsWith('/config') || path.endsWith('/delete-local')) drives = drives.slice(0, 1);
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
    drives = ['Anime', 'Movies'].map(name => ({ name, location: `/${name}`, last_synced: null }));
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
const send = status =>
    act(async () => {
        const event = { event: 'status_change', module: 'sync_gdrive', status };
        stream.onmessage({ data: JSON.stringify(event) });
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

const SHRINK = [
    ['a settings save that removes one', () => configAPI.updateConfig({ sync_gdrive: {} })],
    ["the delete of one's folder", () => postersAPI.deleteGdriveLocal({ location: '/Movies' })],
];

it.each(SHRINK)('the Assets strip counts the drives again after %s', async (_label, change) => {
    openStrip();
    await screen.findByText('2 GDrive sources');
    cleanup();

    await change();

    openStrip();
    expect(await screen.findByText('1 GDrive source')).toBeInTheDocument();
});

it.each(SHRINK)('GDrive Sources lists the drives again after %s', async (_label, change) => {
    await openPage();
    expect(screen.getByRole('button', { name: 'Sync Movies' })).toBeInTheDocument();
    cleanup();

    await change();

    await openPage();
    expect(screen.queryByRole('button', { name: 'Sync Movies' })).toBeNull();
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
