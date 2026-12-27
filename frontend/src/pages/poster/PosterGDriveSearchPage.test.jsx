/** A queued job is not a finished sync, and a file's date is not a sync time. */
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { formatDate } from '../../utils/datetime.js';

const posters = {
    searchGoogleDrive: vi.fn(() =>
        Promise.resolve({ data: { sources: [{ name: 'Movies', last_synced: null }] } })
    ),
    syncGDriveFolders: vi.fn(),
};
const toast = { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() };

vi.mock('../../utils/api/posters.js', () => ({ postersAPI: posters }));
vi.mock('../../contexts/ToastContext.jsx', () => ({ useToast: () => toast }));
vi.mock('../../hooks/useModuleEvents.js', () => ({ useModuleEvents: () => {} }));

const { default: PosterGDriveSearchPage } = await import('./PosterGDriveSearchPage.jsx');

const renderPage = () =>
    render(
        <MemoryRouter>
            <PosterGDriveSearchPage />
        </MemoryRouter>
    );

const click = async name => {
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name }));
};

describe('PosterGDriveSearchPage sync toasts', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it.each([
        ['Sync all', /^sync all$/i],
        ['one folder', 'Sync Movies'],
    ])('%s shows the server message on success', async (_label, name) => {
        posters.syncGDriveFolders.mockResolvedValue({
            success: true,
            message: "A GDrive sync covering 'Movies' is already running (job 7)",
        });

        await click(name);

        await waitFor(() =>
            expect(toast.success).toHaveBeenCalledWith(
                "A GDrive sync covering 'Movies' is already running (job 7)"
            )
        );
    });

    it.each([
        ['Sync all', /^sync all$/i],
        ['one folder', 'Sync Movies'],
    ])('%s shows the server message when refused', async (_label, name) => {
        const busy =
            "A GDrive sync is already running (job 7); sync 'Movies' again once it finishes";
        posters.syncGDriveFolders.mockRejectedValue(new Error(busy));

        await click(name);

        await waitFor(() => expect(toast.error).toHaveBeenCalledWith(busy));
        expect(toast.success).not.toHaveBeenCalled();
    });
});

describe('PosterGDriveSearchPage last sync', () => {
    const DAY = 24 * 60 * 60 * 1000;
    const daysAgo = days => new Date(Date.now() - days * DAY).toISOString();
    const today = daysAgo(0);
    const lastMonth = daysAgo(30);

    const sources = [
        { name: 'Anime', file_count: 1, last_updated: '20261128', last_synced: lastMonth },
        { name: 'Extras', file_count: 1, last_updated: '20261128', last_synced: null },
        { name: 'Movies', file_count: 1, last_updated: '20200101', last_synced: today },
    ];
    const listed = () =>
        screen
            .getAllByRole('button', { name: /^Sync (Anime|Extras|Movies)$/ })
            .map(button => button.getAttribute('aria-label').replace('Sync ', ''));
    const row = name =>
        within(screen.getByRole('button', { name: `Sync ${name}` }).closest('.grid'));

    beforeEach(async () => {
        posters.searchGoogleDrive.mockResolvedValueOnce({ data: { sources } });
        renderPage();
        await screen.findByRole('button', { name: 'Sync Movies' });
    });

    it('shows when each source was synced, whatever the date of its files', () => {
        expect(row('Movies').getByText(formatDate(today))).toBeInTheDocument();
        expect(row('Movies').getByText('Synced')).toBeInTheDocument();
        expect(row('Anime').getByText(formatDate(lastMonth))).toBeInTheDocument();
        expect(row('Extras').getByText('Not recorded')).toBeInTheDocument();
        expect(row('Extras').getByText('No record')).toBeInTheDocument();
        expect(screen.getByText(new RegExp(`last sync ${formatDate(today)}$`))).toBeInTheDocument();
    });

    it.each([
        ['Stale (>7 days)', ['Anime']],
        ['No sync recorded', ['Extras']],
    ])('filters on %s', (name, expected) => {
        fireEvent.click(screen.getByRole('radio', { name }));
        expect(listed()).toEqual(expected);
    });

    it('sorts by the last sync, the newest first', () => {
        fireEvent.change(screen.getByRole('combobox', { name: 'Sort sources' }), {
            target: { value: 'last_synced' },
        });
        expect(listed()).toEqual(['Movies', 'Anime', 'Extras']);
    });
});
