import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { ConfirmProvider } from '../../contexts/ConfirmContext.jsx';
import { SearchCoordinatorProvider } from '../../contexts/SearchCoordinatorContext.jsx';
import { UIStateProvider } from '../../contexts/UIStateContext.jsx';
import { apiCore } from '../../utils/api/core.js';
import { clearStreamToken } from '../../utils/api/streamAuth.js';

const toast = { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() };
vi.mock('../../contexts/ToastContext.jsx', () => ({ useToast: () => toast }));

const PosterAssetsSearchPage = (await import('./PosterAssetsSearchPage.jsx')).default;

const json = (body, status = 200) =>
    new Response(JSON.stringify(body), {
        status,
        headers: { 'content-type': 'application/json' },
    });

const HEAT = { id: 1, title: 'Heat', file: '/posters/Heat (1995).jpg' };

const listed = collections => json({ success: true, data: { collections } });
const unreadable = () => json({ success: false, message: 'db locked' }, 500);

/** `collections`: the list, or a function that answers its request, as `browse` and `stats` are. */
const renderPage = ({ collections = [], items = [HEAT], ...rest }) => {
    const answers = {
        ...rest,
        collections: Array.isArray(collections) ? () => listed(collections) : collections,
    };
    vi.stubGlobal(
        'fetch',
        vi.fn(async (url, init = {}) => {
            const path = new URL(url, 'http://chub').pathname;
            if (path.endsWith('/stream-token')) return json({ success: true, data: {} });
            if (init.method === 'DELETE') return answers.delete(path);
            if (init.method === 'POST') return answers.post(url, init.body);
            if (path.endsWith('/posters/analyze')) return answers.analyze();
            if (path.endsWith('/posters/stats') && answers.stats) return answers.stats();
            if (path.endsWith('/posters/browse')) {
                if (answers.browse) return answers.browse();
                return json({ success: true, data: { items, total: items.length } });
            }
            if (path.endsWith('/collections')) return answers.collections();
            return json({ success: true, data: {} });
        })
    );
    render(
        <MemoryRouter>
            <UIStateProvider>
                <ConfirmProvider>
                    <SearchCoordinatorProvider>
                        <PosterAssetsSearchPage />
                    </SearchCoordinatorProvider>
                </ConfirmProvider>
            </UIStateProvider>
        </MemoryRouter>
    );
};

describe('PosterAssetsSearchPage', () => {
    beforeEach(() => {
        localStorage.clear();
        apiCore.cache.clear();
        apiCore.requestTracker.requests.clear();
        clearStreamToken();
        vi.clearAllMocks();
    });
    afterEach(() => {
        vi.unstubAllGlobals();
        vi.restoreAllMocks();
    });

    it('says that the posters could not be loaded, and loads them on Retry', async () => {
        let answer = unreadable;
        renderPage({ browse: () => answer() });
        expect(await screen.findByText('Error loading posters: db locked')).toBeInTheDocument();
        expect(screen.queryByText('No posters found')).toBeNull();

        answer = () => json({ success: true, data: { items: [HEAT], total: 1 } });
        fireEvent.click(screen.getByRole('button', { name: 'Retry' }));

        expect(await screen.findByText('Posters (1)')).toBeInTheDocument();
        expect(screen.queryByText(/Error loading posters/)).toBeNull();
    });

    it('shows no figures when the stats could not be loaded', async () => {
        renderPage({ stats: unreadable });

        expect(await screen.findAllByText('could not be loaded')).toHaveLength(3);
        expect(screen.getAllByText('—')).toHaveLength(3);
    });

    it('shows a real zero when nothing is cached yet', async () => {
        renderPage({
            stats: () => json({ success: true, data: { poster_cache_count: 0, gdrive_stats: [] } }),
        });

        expect(await screen.findByText('0 GDrive sources')).toBeInTheDocument();
        expect(screen.getByText('0')).toBeInTheDocument();
    });

    it('dates the last sync by the sync, not by the newest file', async () => {
        const hoursAgo = hours => new Date(Date.now() - hours * 60 * 60 * 1000).toISOString();
        const drives = [
            { location: '/a', last_updated: '20200101', last_synced: hoursAgo(50) },
            { location: '/b', last_updated: '20200101', last_synced: hoursAgo(2.5) },
            { location: '/c', last_updated: '20200101', last_synced: null },
        ];
        renderPage({ stats: () => json({ success: true, data: { gdrive_stats: drives } }) });

        expect(await screen.findByText('3 GDrive sources')).toBeInTheDocument();
        expect(screen.getByText('2h ago')).toBeInTheDocument();
    });

    it('keeps the cached figure when a filter finds nothing', async () => {
        renderPage({
            items: [],
            stats: () => json({ success: true, data: { poster_cache_count: 71234 } }),
        });

        expect(await screen.findByText('No posters found')).toBeInTheDocument();
        expect(await screen.findByText((71234).toLocaleString())).toBeInTheDocument();
        expect(screen.getAllByText(/cached/i)).toHaveLength(1);
    });

    it('counts the files on each click', async () => {
        const data = { file_count: 1234, size_bytes: 5 * 1024 * 1024, files: [] };
        renderPage({ analyze: () => json({ success: true, data }) });

        fireEvent.click(await screen.findByRole('button', { name: 'Analyze' }));

        expect(await screen.findByText('1234')).toBeInTheDocument();
        expect(screen.getByText('5.00 MB')).toBeInTheDocument();

        fireEvent.click(screen.getByRole('button', { name: 'Close modal' }));
        await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
        data.file_count = 1235;
        fireEvent.click(screen.getByRole('button', { name: 'Analyze' }));

        expect(await screen.findByText('1235')).toBeInTheDocument();
    });

    it('shows no counts when the analysis fails', async () => {
        renderPage({ analyze: () => json({ success: false, message: 'not a directory' }, 400) });

        fireEvent.click(await screen.findByRole('button', { name: 'Analyze' }));

        await waitFor(() => expect(toast.error).toHaveBeenCalled());
        expect(screen.queryByRole('dialog')).toBeNull();
    });

    it('keeps the dialog open when a delete fails', async () => {
        renderPage({ delete: () => json({ success: false, message: 'read-only' }, 500) });
        fireEvent.click(await screen.findByRole('button', { name: 'Delete poster' }));
        const dialog = await screen.findByRole('dialog');

        fireEvent.click(within(dialog).getByRole('button', { name: /Delete/ }));

        await waitFor(() => expect(toast.error).toHaveBeenCalled());
        await waitFor(() =>
            expect(within(dialog).getByRole('button', { name: /Delete/ })).toBeEnabled()
        );
        expect(screen.getByRole('dialog')).toBeInTheDocument();
        expect(toast.success).not.toHaveBeenCalled();
    });

    it('shows what a collection holds after a poster is added and removed', async () => {
        const favourites = { id: 3, name: 'Favourites', posters: [], poster_count: 0 };
        const hold = posters => {
            Object.assign(favourites, { posters, poster_count: posters.length });
            return json({ success: true });
        };
        renderPage({
            collections: [favourites],
            post: () => hold([{ id: 1, title: 'Heat in here' }]),
            delete: () => hold([]),
        });
        fireEvent.click(await screen.findByRole('button', { name: 'Add to collection' }));
        const dialog = await screen.findByRole('dialog');
        fireEvent.change(within(dialog).getByRole('combobox'), { target: { value: '3' } });

        fireEvent.click(within(dialog).getByRole('button', { name: /Add/ }));

        fireEvent.click(await screen.findByRole('button', { name: /Favourites.*1 posters/ }));
        fireEvent.click(await screen.findByRole('button', { name: 'Remove from collection' }));

        expect(await screen.findByText('(0 posters)')).toBeInTheDocument();
        expect(screen.queryByText('Heat in here')).toBeNull();
    });

    it('takes a deleted poster out of its collection', async () => {
        const posters = [{ id: 1, title: 'Heat' }];
        const favourites = { id: 3, name: 'Favourites', posters, poster_count: 1 };
        renderPage({
            collections: [favourites],
            delete: () => {
                Object.assign(favourites, { posters: [], poster_count: 0 });
                return json({ success: true });
            },
        });
        expect(await screen.findByText('(1 posters)')).toBeInTheDocument();
        fireEvent.click(await screen.findByRole('button', { name: 'Delete poster' }));
        const dialog = await screen.findByRole('dialog');

        fireEvent.click(within(dialog).getByRole('button', { name: /Delete/ }));

        expect(await screen.findByText('(0 posters)')).toBeInTheDocument();
    });

    it('enlarges the original file, names its folder, and offers its download', async () => {
        const special = {
            id: 7,
            title: 'Dark',
            year: 2017,
            season_number: 0,
            folder: '/posters/CL2K/Specials/',
            file: 'Dark - Specials.jpg',
        };
        renderPage({ items: [special] });

        fireEvent.click(await screen.findByRole('button', { name: 'Enlarge Dark (2017 S00)' }));

        const dialog = await screen.findByRole('dialog');
        expect(within(dialog).getByText('Dark (2017) — S00')).toBeInTheDocument();
        expect(within(dialog).getByText('Folder').nextSibling).toHaveTextContent(/^Specials$/);
        const shown = new URL(within(dialog).getByRole('img').src, 'http://chub');
        expect(shown.pathname).toBe('/api/posters/preview');
        expect(shown.searchParams.get('path')).toBe(special.file);

        fireEvent.click(within(dialog).getByRole('button', { name: /Download/ }));

        expect(await screen.findByText('Download Poster')).toBeInTheDocument();
        expect(screen.getAllByRole('dialog')).toHaveLength(1);
    });

    it('sends the quality of a download only when the image is re-encoded', async () => {
        const sent = [];
        vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
        Object.assign(URL, { createObjectURL: () => 'blob:x', revokeObjectURL: () => {} });
        renderPage({
            post: url => {
                sent.push(url);
                return new Response('img', { status: 200 });
            },
        });
        const open = async () => {
            fireEvent.click(await screen.findByRole('button', { name: 'Download poster' }));
            return screen.findByRole('dialog');
        };
        const send = async dialog => {
            fireEvent.click(within(dialog).getByRole('button', { name: /Download/ }));
            await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
        };

        await send(await open());
        const dialog = await open();
        fireEvent.change(within(dialog).getByRole('combobox'), { target: { value: 'webp' } });
        await send(dialog);

        expect(sent).toEqual([
            '/api/posters/1/download',
            '/api/posters/1/download?format=webp&quality=85',
        ]);
    });

    it('creates the first collection under the typed name and lists it', async () => {
        const collections = [];
        renderPage({
            collections,
            post: (_url, body) => {
                collections.push({ id: 3, posters: [], poster_count: 0, ...JSON.parse(body) });
                return json({ success: true });
            },
        });
        fireEvent.click(await screen.findByRole('button', { name: /Create/ }));
        const dialog = await screen.findByRole('dialog');
        fireEvent.change(within(dialog).getByRole('textbox'), { target: { value: ' Night ' } });

        fireEvent.click(within(dialog).getByRole('button', { name: /Create/ }));

        expect(await screen.findByRole('button', { name: /Night/ })).toBeInTheDocument();
        expect(collections[0].name).toBe('Night');
        expect(screen.queryByRole('dialog')).toBeNull();
    });

    const openAdd = async () => {
        fireEvent.click(await screen.findByRole('button', { name: 'Add to collection' }));
        return within(await screen.findByRole('dialog'));
    };
    const UNREAD = 'The current collections could not be loaded.';

    it('says how to get a collection when there is none to add a poster to', async () => {
        renderPage({});

        const dialog = await openAdd();

        expect(await dialog.findByText(/^There is no collection yet/)).toBeInTheDocument();
        expect(dialog.queryByRole('combobox')).toBeNull();
        expect(dialog.getByRole('button', { name: /Add/ })).toBeDisabled();
        expect(screen.queryByText(UNREAD)).toBeNull();
        expect(
            screen.getByText('Collections', { exact: false, selector: 'h2' })
        ).not.toHaveTextContent('(');
    });

    it('does not call unread collections none, on the page or in the dialog', async () => {
        renderPage({ collections: unreadable });
        expect(await screen.findByText(UNREAD)).toBeInTheDocument();

        const dialog = await openAdd();

        expect(dialog.getByText(UNREAD)).toBeInTheDocument();
        expect(dialog.queryByText(/There is no collection/)).toBeNull();
    });

    it('lists a collection created while the first read is open', async () => {
        const collections = [];
        const open = [];
        renderPage({
            collections: () => {
                const answer = listed([...collections]);
                return new Promise(resolve => open.push(() => resolve(answer)));
            },
            post: (_url, body) => {
                collections.push({ id: 3, posters: [], poster_count: 0, ...JSON.parse(body) });
                return json({ success: true });
            },
        });
        fireEvent.click(await screen.findByRole('button', { name: /Create/ }));
        const dialog = await screen.findByRole('dialog');
        fireEvent.change(within(dialog).getByRole('textbox'), { target: { value: 'Night' } });
        fireEvent.click(within(dialog).getByRole('button', { name: /Create/ }));
        await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());

        open[0]();
        await waitFor(() => expect(open).toHaveLength(2));
        open[1]();

        expect(await screen.findByRole('button', { name: /Night/ })).toBeInTheDocument();
    });

    it('waits for the first read before it says there is none', async () => {
        let answer;
        renderPage({ collections: () => new Promise(resolve => (answer = resolve)) });
        const dialog = await openAdd();
        expect(dialog.getByText('Loading the collections...')).toBeInTheDocument();

        answer(listed([{ id: 3, name: 'Favourites', posters: [], poster_count: 0 }]));

        expect(await dialog.findByRole('option', { name: 'Favourites' })).toBeInTheDocument();
    });

    it('says so when the list left after a delete could not be read again', async () => {
        let answer = () => listed([{ id: 3, name: 'Favourites', posters: [], poster_count: 0 }]);
        renderPage({
            collections: () => answer(),
            delete: () => {
                answer = unreadable;
                return json({ success: true });
            },
        });
        fireEvent.click(await screen.findByRole('button', { name: 'Delete collection' }));

        fireEvent.click(
            within(await screen.findByRole('dialog')).getByRole('button', { name: 'Delete' })
        );

        expect(await screen.findByText(UNREAD)).toBeInTheDocument();
        expect(screen.getByRole('button', { name: /Favourites/ })).toBeInTheDocument();

        const dialog = await openAdd();
        expect(dialog.getByText(UNREAD)).toBeInTheDocument();
        expect(dialog.getByRole('option', { name: 'Favourites' })).toBeInTheDocument();
    });

    it('forgets the picked collection on Cancel', async () => {
        renderPage({
            collections: [{ id: 3, name: 'Favourites', posters: [], poster_count: 0 }],
        });
        await screen.findByRole('button', { name: /Favourites/ });
        const first = await openAdd();
        fireEvent.change(first.getByRole('combobox'), { target: { value: '3' } });
        fireEvent.click(first.getByRole('button', { name: 'Cancel' }));

        const second = await openAdd();

        expect(second.getByRole('combobox')).toHaveValue('');
        expect(second.getByRole('button', { name: /Add/ })).toBeDisabled();
    });
});
