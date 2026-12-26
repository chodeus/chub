import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { ConfirmProvider } from '../../contexts/ConfirmContext.jsx';
import { SearchCoordinatorProvider } from '../../contexts/SearchCoordinatorContext.jsx';
import { UIStateProvider } from '../../contexts/UIStateContext.jsx';
import { apiCore } from '../../utils/api/core.js';

const toast = { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() };
vi.mock('../../contexts/ToastContext.jsx', () => ({ useToast: () => toast }));
vi.mock('../../hooks/useStreamToken.js', () => ({ useStreamToken: () => null }));

const PosterAssetsSearchPage = (await import('./PosterAssetsSearchPage.jsx')).default;

const json = (body, status = 200) =>
    new Response(JSON.stringify(body), {
        status,
        headers: { 'content-type': 'application/json' },
    });

const renderPage = ({ collections = [], ...rest }) => {
    const answers = { collections, ...rest };
    vi.stubGlobal(
        'fetch',
        vi.fn(async (url, init = {}) => {
            const path = new URL(url, 'http://chub').pathname;
            if (init.method === 'DELETE') return answers.delete(path);
            if (init.method === 'POST') return answers.post(path);
            if (path.endsWith('/posters/analyze')) return answers.analyze();
            if (path.endsWith('/posters/browse')) {
                const items = [{ id: 1, title: 'Heat', file: '/posters/Heat (1995).jpg' }];
                return json({ success: true, data: { items, total: 1 } });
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
        vi.clearAllMocks();
    });
    afterEach(() => vi.unstubAllGlobals());

    it('counts the files on each click', async () => {
        const data = { file_count: 1234, size_bytes: 5 * 1024 * 1024, files: [] };
        renderPage({ analyze: () => json({ success: true, data }) });

        fireEvent.click(await screen.findByRole('button', { name: 'Analyze' }));

        expect(await screen.findByText('1234')).toBeInTheDocument();
        expect(screen.getByText('5.00 MB')).toBeInTheDocument();

        fireEvent.keyDown(document, { key: 'Escape' });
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
});
