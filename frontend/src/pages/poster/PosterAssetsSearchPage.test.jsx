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

const renderPage = ({ collections = [], items = [HEAT], ...rest }) => {
    const answers = { collections, ...rest };
    vi.stubGlobal(
        'fetch',
        vi.fn(async (url, init = {}) => {
            const path = new URL(url, 'http://chub').pathname;
            if (path.endsWith('/stream-token')) return json({ success: true, data: {} });
            if (init.method === 'DELETE') return answers.delete(path);
            if (init.method === 'POST') return answers.post(url, init.body);
            if (path.endsWith('/posters/analyze')) return answers.analyze();
            if (path.endsWith('/posters/browse')) {
                return json({ success: true, data: { items, total: items.length } });
            }
            const data = path.endsWith('/collections') ? { collections: answers.collections } : {};
            return json({ success: true, data });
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
        clearStreamToken();
        vi.clearAllMocks();
    });
    afterEach(() => {
        vi.unstubAllGlobals();
        vi.restoreAllMocks();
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

    it('creates a collection under the typed name and lists it', async () => {
        const collections = [{ id: 3, name: 'Favourites', posters: [], poster_count: 0 }];
        renderPage({
            collections,
            post: (_url, body) => {
                collections.push({ id: 4, posters: [], poster_count: 0, ...JSON.parse(body) });
                return json({ success: true });
            },
        });
        fireEvent.click(await screen.findByRole('button', { name: /Create/ }));
        const dialog = await screen.findByRole('dialog');
        fireEvent.change(within(dialog).getByRole('textbox'), { target: { value: ' Night ' } });

        fireEvent.click(within(dialog).getByRole('button', { name: /Create/ }));

        expect(await screen.findByRole('button', { name: /Night/ })).toBeInTheDocument();
        expect(collections[1].name).toBe('Night');
        expect(screen.queryByRole('dialog')).toBeNull();
    });
});
