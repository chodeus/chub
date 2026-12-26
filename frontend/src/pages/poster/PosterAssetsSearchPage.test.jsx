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

const renderPage = answers => {
    vi.stubGlobal(
        'fetch',
        vi.fn(async (url, init = {}) => {
            const path = new URL(url, 'http://chub').pathname;
            if (init.method === 'DELETE') return answers.delete();
            if (path.endsWith('/posters/analyze')) return answers.analyze();
            if (path.endsWith('/posters/browse')) {
                const items = [{ id: 1, title: 'Heat', file: '/posters/Heat (1995).jpg' }];
                return json({ success: true, data: { items, total: 1 } });
            }
            return json({ success: true, data: path.endsWith('/collections') ? [] : {} });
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
});
