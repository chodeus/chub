import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { UIStateProvider } from '../../contexts/UIStateContext.jsx';
import { apiCore } from '../../utils/api/core.js';

const toast = { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() };
vi.mock('../../contexts/ToastContext', () => ({ useToast: () => toast }));

const { InstancesPage } = await import('./InstancesPage.jsx');

const json = (body, status = 200) =>
    new Response(JSON.stringify(body), {
        status,
        headers: { 'content-type': 'application/json' },
    });

const instanceList = ({ list: configured, musicStats, failingService }) => {
    if (configured) return configured;
    const list = { plex: { Chodeus: { url: 'http://plex:32400', api: '***' } } };
    if (musicStats) list.lidarr = { Music: { url: 'http://lidarr:8686', api: '***' } };
    if (failingService) list[failingService] = { Chodeus: { url: 'http://s:8989', api: '***' } };
    return list;
};

const healthReply = (server, url) => {
    if (server.healthDown) return json({ success: false, message: 'down' }, 500);
    // Like the backend: without a service, the first match (Plex) answers.
    const service = new URL(url, 'http://chub').searchParams.get('service') || 'plex';
    const works = server.tokenWorks && service !== server.failingService;
    const status = works ? 'healthy' : 'unhealthy';
    return json({ success: true, data: { service, status, response_time_ms: server.ping } });
};

// Only HTTP and toasts are faked; the page, the card and apiCore are real.
const stubServer = server => {
    vi.stubGlobal(
        'fetch',
        vi.fn(async (url, init = {}) => {
            const path = String(url).split('?')[0];
            if (init.method === 'PUT' || init.method === 'DELETE') await server.changeAnswer;
            if (path.endsWith('/instances/test')) {
                const { service } = JSON.parse(init.body);
                return server.tokenWorks && service !== server.failingService
                    ? json({ success: true, message: 'Connection successful' })
                    : json({ success: false, message: 'Invalid credentials' }, 401);
            }
            if (/\/instances\/\w+\/health$/.test(path)) {
                return healthReply(server, url);
            }
            if (/\/instances\/\w+$/.test(path) && init.method === 'PUT') {
                if (server.saveFails) return json({ success: false, message: 'read-only' }, 500);
                server.saved = JSON.parse(init.body);
                server.onChange?.();
                return json({ success: true, message: 'updated', ...server.updated });
            }
            if (/\/instances\/\w+$/.test(path) && init.method === 'DELETE') {
                server.onChange?.();
                return json({ success: true, ...server.deleted });
            }
            if (path.endsWith('/instances/Main/stats')) {
                const kind = new URL(url, 'http://chub').searchParams.get('service_type');
                return json({ success: true, data: server.mainStats(kind) });
            }
            if (path.endsWith('/instances/Music/stats')) {
                return json({ success: true, data: server.musicStats });
            }
            if (/\/instances\/\w+$/.test(path) && init.method === 'PATCH') {
                return json({ success: true });
            }
            if (path.endsWith('/instances') && init.method === 'POST') {
                server.added = JSON.parse(init.body);
                return json({ success: true });
            }
            if (path.endsWith('/instances')) {
                if (server.listDown) return json({ success: false, message: 'list down' }, 500);
                await server.listAnswer;
                return json({ success: true, data: instanceList(server) });
            }
            return json({ success: true, data: {} });
        })
    );
};

const renderPage = async () => {
    render(
        <UIStateProvider>
            <InstancesPage />
        </UIStateProvider>
    );
    await screen.findAllByText('Chodeus');
};

const label = text => screen.findByText(text, { selector: 'span' });

describe('InstancesPage health badge', () => {
    beforeEach(() => vi.clearAllMocks());
    afterEach(() => vi.unstubAllGlobals());

    it('shows a health check that fails on page load', async () => {
        stubServer({ tokenWorks: false });
        await renderPage();
        expect(await label('unhealthy')).toBeInTheDocument();
    });

    it('replaces the page-load verdict when Test succeeds', async () => {
        const server = { tokenWorks: false };
        stubServer(server);
        await renderPage();
        await label('unhealthy');

        server.tokenWorks = true;
        fireEvent.click(screen.getByRole('button', { name: 'Test' }));

        expect(await label('healthy')).toBeInTheDocument();
        expect(screen.queryByText('unhealthy')).toBeNull();
    });

    it('replaces the page-load verdict and the failed count after saving a new token', async () => {
        const server = { tokenWorks: false };
        stubServer(server);
        await renderPage();
        await label('unhealthy');

        fireEvent.click(screen.getByRole('button', { name: 'Edit instance' }));
        const dialog = await screen.findByRole('dialog');
        server.tokenWorks = true;
        fireEvent.change(within(dialog).getByLabelText(/api/i), { target: { value: 'new' } });
        fireEvent.click(within(dialog).getByRole('button', { name: /Save Changes/ }));

        expect(await label('healthy')).toBeInTheDocument();
        expect(server.saved.api).toBe('new');
        await waitFor(() => {
            const failed = screen.getByText('Failed').parentElement;
            expect(failed).toHaveTextContent('0');
        });
    });

    it('falls back to the Test result when the health check itself fails', async () => {
        const server = { tokenWorks: false };
        stubServer(server);
        await renderPage();
        await label('unhealthy');

        server.tokenWorks = true;
        server.healthDown = true;
        fireEvent.click(screen.getByRole('button', { name: 'Test' }));

        expect(await label('Healthy')).toBeInTheDocument();
    });

    it('gives same-named instances of two services their own verdicts', async () => {
        stubServer({ tokenWorks: true, failingService: 'sonarr' });
        await renderPage();

        expect(await label('healthy')).toBeInTheDocument();
        expect(await label('unhealthy')).toBeInTheDocument();
    });
});

describe('InstancesPage webhook re-upload toggle', () => {
    beforeEach(() => vi.clearAllMocks());
    afterEach(() => vi.unstubAllGlobals());

    // The poster webhook takes Radarr and Sonarr only.
    it.each([
        ['+ Add Radarr', 1],
        ['+ Add Sonarr', 1],
        ['+ Add Lidarr', 0],
        ['+ Add Plex', 0],
    ])('%s offers %i of it', async (button, count) => {
        stubServer({ tokenWorks: true });
        await renderPage();
        fireEvent.click(screen.getByRole('button', { name: button }));
        const dialog = await screen.findByRole('dialog');
        expect(within(dialog).getByLabelText(/Instance Name/)).toBeInTheDocument();
        expect(within(dialog).queryAllByText('Force re-upload on webhook')).toHaveLength(count);
    });
});

describe('InstancesPage Lidarr sync state', () => {
    beforeEach(() => vi.clearAllMocks());
    afterEach(() => {
        vi.unstubAllGlobals();
        apiCore.clearCache();
    });

    // The Lidarr's card: the parent of the row that holds its name and its details button.
    const musicCard = async () => {
        let row = await screen.findByText('Music');
        while (!within(row).queryByRole('button', { name: 'Show details' })) {
            row = row.parentElement;
        }
        return within(row.parentElement);
    };

    it('says a Lidarr the media cache leaves out is not synced, and why in its details', async () => {
        const why = 'No module reads its music from the media cache.';
        stubServer({
            tokenWorks: true,
            musicStats: { total_media: 0, snapshot_age_seconds: null, not_cached: why },
        });
        await renderPage();
        const music = await musicCard();

        expect(await music.findByText('not synced')).toBeInTheDocument();
        expect(music.queryByText(why)).toBeNull();
        fireEvent.click(music.getByRole('button', { name: 'Show details' }));

        expect(music.getByText(why)).toBeInTheDocument();
        expect(music.queryByText('synced')).toBeNull();
    });

    it('shows the ping, 0 ms too, before the sync state', async () => {
        const musicStats = { total_media: 0, snapshot_age_seconds: null, not_cached: 'Unread.' };
        stubServer({ tokenWorks: true, ping: 0, musicStats });
        await renderPage();

        expect(await (await musicCard()).findByText('0 ms · not synced')).toBeInTheDocument();
    });

    it('shows when a Lidarr that a module reads was last synced', async () => {
        stubServer({
            tokenWorks: true,
            musicStats: { total_media: 5, snapshot_age_seconds: 120, not_cached: null },
        });
        await renderPage();
        const music = await musicCard();
        fireEvent.click(music.getByRole('button', { name: 'Show details' }));

        expect(await music.findByText('synced')).toBeInTheDocument();
        expect(music.queryByText('not synced')).toBeNull();
        expect(music.queryByText(/No module reads/)).toBeNull();
    });

    it('asks for the stats of a Lidarr again once its edit is saved', async () => {
        const synced = { total_media: 5, snapshot_age_seconds: 120, not_cached: null };
        const server = { tokenWorks: true, musicStats: synced };
        stubServer(server);
        await renderPage();
        const music = await musicCard();
        fireEvent.click(music.getByRole('button', { name: 'Show details' }));
        await music.findByText('synced');

        server.musicStats = { ...synced, not_cached: 'No module reads its music.' };
        fireEvent.click(music.getByRole('button', { name: 'Edit instance' }));
        const dialog = await screen.findByRole('dialog');
        fireEvent.change(within(dialog).getByLabelText(/api/i), { target: { value: 'new' } });
        fireEvent.click(within(dialog).getByRole('button', { name: /Save Changes/ }));

        expect(await (await musicCard()).findByText('not synced')).toBeInTheDocument();
    });
});

describe('InstancesPage with a Radarr and a Sonarr of one name', () => {
    beforeEach(() => vi.clearAllMocks());
    afterEach(() => {
        vi.unstubAllGlobals();
        apiCore.clearCache();
    });

    const renderPair = async (radarrAfter, answers) => {
        const app = { url: 'http://app', api: '***' };
        const plex = { Chodeus: app };
        const server = {
            tokenWorks: true,
            list: { radarr: { Main: app }, sonarr: { Main: app }, plex },
            // Like the backend: the Sonarr is left out while a Radarr has its name.
            mainStats: kind => ({
                not_cached: kind === 'sonarr' && server.list.radarr.Main ? 'Same name.' : null,
            }),
            onChange: () => {
                server.list = { radarr: radarrAfter(app), sonarr: { Main: app }, plex };
            },
            ...answers,
        };
        stubServer(server);
        await renderPage();
        expect(await screen.findAllByText(/not synced/)).toHaveLength(1);
    };

    const renameRadarr = async () => {
        fireEvent.click(screen.getAllByRole('button', { name: 'Edit instance' })[0]);
        const dialog = await screen.findByRole('dialog');
        const name = within(dialog).getByLabelText(/Instance Name/);
        fireEvent.change(name, { target: { value: 'Movies' } });
        fireEvent.click(within(dialog).getByRole('button', { name: /Save Changes/ }));
        await screen.findByText('Movies');
    };

    it('no longer says the Sonarr is not synced once the Radarr is renamed', async () => {
        await renderPair(app => ({ Movies: app }));

        await renameRadarr();

        await waitFor(() => expect(screen.queryByText(/not synced/)).toBeNull());
        expect(toast.success).toHaveBeenCalledWith('Instance updated successfully: Movies');
        expect(toast.warning).not.toHaveBeenCalled();
    });

    it('no longer says so once the Radarr is deleted', async () => {
        await renderPair(() => ({}), { deleted: { data: { cache_cleared: true } } });

        fireEvent.click(screen.getAllByRole('button', { name: 'Delete instance' })[0]);
        const dialog = await screen.findByRole('dialog');
        fireEvent.click(within(dialog).getByRole('button', { name: /Delete/ }));

        await waitFor(() => {
            // One card named Main is left: neither the loading view nor the old pair passes.
            expect(screen.getAllByText('Main')).toHaveLength(1);
            expect(screen.queryByText(/not synced/)).toBeNull();
        });
    });

    it('warns when modules still list the old name', async () => {
        const message = "Instance 'Movies' updated. Select 'Movies' in each module.";
        await renderPair(app => ({ Movies: app }), {
            updated: { message, data: { refs_kept: 2 } },
        });

        await renameRadarr();

        expect(toast.warning).toHaveBeenCalledWith(message);
        expect(toast.success).not.toHaveBeenCalled();
    });
});

describe('InstancesPage that fails to load', () => {
    beforeEach(() => vi.clearAllMocks());
    afterEach(() => vi.unstubAllGlobals());

    it('loads after Retry', async () => {
        const server = { tokenWorks: true, listDown: true };
        stubServer(server);
        render(
            <UIStateProvider>
                <InstancesPage />
            </UIStateProvider>
        );
        await screen.findByText(/Error loading instances/);
        server.listDown = false;

        fireEvent.click(screen.getByRole('button', { name: 'Retry' }));

        expect(await screen.findByText('Chodeus')).toBeInTheDocument();
    });
});

describe('InstancesPage add and edit form', () => {
    beforeEach(() => vi.clearAllMocks());
    afterEach(() => {
        vi.unstubAllGlobals();
        apiCore.clearCache();
    });

    const type = (dialog, field, value) =>
        fireEvent.change(within(dialog).getByLabelText(field), { target: { value } });

    it('adds an instance once every required field is filled in', async () => {
        const server = { tokenWorks: true };
        stubServer(server);
        await renderPage();
        fireEvent.click(screen.getByRole('button', { name: '+ Add Radarr' }));
        const dialog = await screen.findByRole('dialog');
        type(dialog, /Instance Name/, 'Movies');
        type(dialog, /URL/, 'http://radarr:7878');
        fireEvent.click(within(dialog).getByRole('button', { name: 'Add Instance' }));
        expect(await within(dialog).findByText('API Key is required')).toBeInTheDocument();
        expect(server.added).toBeUndefined();

        type(dialog, /API Key/, 'token');
        fireEvent.click(within(dialog).getByRole('button', { name: 'Add Instance' }));

        await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
        expect(server.added).toEqual({
            service: 'radarr',
            name: 'Movies',
            url: 'http://radarr:7878',
            api: 'token',
            webhook_force_reupload: false,
        });
        expect(toast.success).toHaveBeenCalledWith('Instance added successfully: Movies');
    });

    it.each([
        ['connection test', { tokenWorks: false }],
        ['save', { tokenWorks: true, saveFails: true }],
    ])('keeps the form open, with its text, when the %s fails', async (_step, server) => {
        stubServer(server);
        await renderPage();
        fireEvent.click(screen.getByRole('button', { name: 'Edit instance' }));
        const dialog = await screen.findByRole('dialog');
        type(dialog, /Instance Name/, 'Renamed');
        fireEvent.click(within(dialog).getByRole('button', { name: 'Save Changes' }));

        await waitFor(() => expect(toast.error).toHaveBeenCalled());
        expect(within(dialog).getByRole('button', { name: 'Save Changes' })).toBeEnabled();
        expect(within(dialog).getByLabelText(/Instance Name/)).toHaveValue('Renamed');
    });

    it('keeps a half-typed form when the list reloads under it', async () => {
        const server = { tokenWorks: true };
        stubServer(server);
        await renderPage();
        fireEvent.click(screen.getByRole('button', { name: 'Edit instance' }));
        type(await screen.findByRole('dialog'), /Instance Name/, 'Half');
        let answerList;
        server.listAnswer = new Promise(resolve => (answerList = resolve));
        // As when the switch was used just before Edit; the dialog covers it by now.
        fireEvent.click(screen.getByLabelText('Enable Chodeus'));
        await screen.findByText('Loading instances...');

        answerList();

        await screen.findByText('Chodeus');
        const dialog = screen.getByRole('dialog');
        expect(within(dialog).getByLabelText(/Instance Name/)).toHaveValue('Half');
    });
});

describe('InstancesPage delete', () => {
    beforeEach(() => vi.clearAllMocks());
    afterEach(() => vi.unstubAllGlobals());

    const deleteChodeus = async deleted => {
        stubServer({ tokenWorks: true, deleted });
        await renderPage();
        fireEvent.click(screen.getByRole('button', { name: 'Delete instance' }));
        const dialog = await screen.findByRole('dialog');
        expect(dialog).toHaveTextContent('also removes the library it read from this instance');
        expect(dialog).toHaveTextContent('unless another instance has the same name');
        fireEvent.click(within(dialog).getByRole('button', { name: /Delete/ }));
    };

    it('reads the media lists again afterwards', async () => {
        apiCore.cache.set('/media/statistics', { data: 'old', expiry: Date.now() + 60000 });

        await deleteChodeus({ message: 'deleted', data: { cache_cleared: true } });

        await waitFor(() => expect(toast.success).toHaveBeenCalled());
        expect(apiCore.cache.has('/media/statistics')).toBe(false);
        expect(toast.warning).not.toHaveBeenCalled();
    });

    it('says when the cached library could not be removed', async () => {
        const message = 'deleted, but the Library still lists its media';

        await deleteChodeus({ message, data: { cache_cleared: false } });

        await waitFor(() => expect(toast.warning).toHaveBeenCalledWith(message));
        expect(toast.success).not.toHaveBeenCalled();
    });
});

describe('InstancesPage dialog during its request', () => {
    beforeEach(() => vi.clearAllMocks());
    afterEach(() => vi.unstubAllGlobals());

    it.each([
        ['Edit instance', 'Save Changes', 'Saving...'],
        ['Delete instance', 'Delete Instance', 'Deleting...'],
    ])('%s stays open until the answer is in', async (open, send, busy) => {
        let answer;
        stubServer({ tokenWorks: true, changeAnswer: new Promise(resolve => (answer = resolve)) });
        await renderPage();
        fireEvent.click(screen.getByRole('button', { name: open }));
        const dialog = await screen.findByRole('dialog');
        fireEvent.click(within(dialog).getByRole('button', { name: send }));
        await within(dialog).findByText(busy);

        fireEvent.keyDown(document, { key: 'Escape' });

        expect(screen.getByRole('dialog')).toBeInTheDocument();
        answer();
        await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
        expect(toast.success).toHaveBeenCalled();
    });
});
