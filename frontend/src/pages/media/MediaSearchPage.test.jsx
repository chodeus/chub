import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { SearchCoordinatorProvider } from '../../contexts/SearchCoordinatorContext.jsx';
import { UIStateProvider } from '../../contexts/UIStateContext.jsx';

const rows = [
    { id: 1, title: 'Queen', asset_type: 'artist', musicbrainz_id: 'artist-id' },
    {
        id: 2,
        title: 'Jazz',
        asset_type: 'album',
        musicbrainz_id: 'group-id',
        parent_title: 'Freddie',
    },
];
const mediaAPI = {
    searchMedia: vi.fn(async ({ type }) => {
        const items = rows.filter(row => !type || row.asset_type === type);
        return { success: true, data: { items, total: items.length } };
    }),
    getPosterUrl: () => null,
    deleteMediaItem: vi.fn(),
};
const toast = { success: vi.fn(), error: vi.fn() };
vi.mock('../../utils/api/media.js', () => ({ mediaAPI }));
vi.mock('../../contexts/ToastContext.jsx', () => ({ useToast: () => toast }));
vi.mock('../../hooks/useStreamToken.js', () => ({ useStreamToken: () => null }));

const MediaSearchPage = (await import('./MediaSearchPage.jsx')).default;

const search = async () => {
    render(
        <UIStateProvider>
            <SearchCoordinatorProvider>
                <MediaSearchPage />
            </SearchCoordinatorProvider>
        </UIStateProvider>
    );
    fireEvent.change(screen.getByLabelText('Search library'), { target: { value: 'e' } });
    await screen.findByText('Queen', {}, { timeout: 3000 });
};

describe('MediaSearchPage music', () => {
    beforeEach(() => localStorage.clear());

    it('links an artist and an album each to its own kind of MusicBrainz page', async () => {
        await search();
        const links = screen.getAllByRole('link', { name: /MusicBrainz|-id/ });
        expect(links.map(link => link.getAttribute('href'))).toEqual([
            'https://musicbrainz.org/artist/artist-id',
            'https://musicbrainz.org/release-group/group-id',
        ]);
    });

    it('names the artist of an album', async () => {
        await search();
        expect(screen.getByText('Freddie')).toBeInTheDocument();
    });

    it('narrows the results to albums', async () => {
        await search();
        fireEvent.click(screen.getByRole('radio', { name: 'Albums' }));
        // Both in one wait: the page hides every row while it searches.
        await waitFor(
            () => {
                expect(screen.getByText('Jazz')).toBeInTheDocument();
                expect(screen.queryByText('Queen')).toBeNull();
            },
            { timeout: 3000 }
        );
    });
});

describe('MediaSearchPage delete', () => {
    beforeEach(() => {
        localStorage.clear();
        vi.clearAllMocks();
    });

    const deleteQueen = async () => {
        await search();
        fireEvent.click(screen.getAllByRole('button', { name: 'Delete' })[0]);
        const dialog = await screen.findByRole('dialog');
        expect(dialog).toHaveTextContent('Queen');
        fireEvent.click(within(dialog).getByRole('button', { name: /Delete/ }));
    };

    it('names the item once it is deleted, and lists what is left', async () => {
        mediaAPI.deleteMediaItem.mockImplementation(async () => {
            mediaAPI.searchMedia.mockResolvedValue({ data: { items: [rows[1]], total: 1 } });
            return { success: true };
        });

        await deleteQueen();

        await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
        expect(toast.success.mock.calls).toEqual([['Deleted "Queen"']]);
        expect(mediaAPI.deleteMediaItem).toHaveBeenCalledWith(1);
        await waitFor(() => expect(screen.queryByText('Queen')).toBeNull());
        expect(await screen.findByText('Jazz')).toBeInTheDocument();
    });

    it('does not say so when it fails, and keeps the dialog', async () => {
        mediaAPI.deleteMediaItem.mockRejectedValue(new Error('Media item not found'));

        await deleteQueen();

        await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Media item not found'));
        const dialog = screen.getByRole('dialog');
        await waitFor(() =>
            expect(within(dialog).getByRole('button', { name: /Delete/ })).toBeEnabled()
        );
        expect(toast.success).not.toHaveBeenCalled();
    });
});
