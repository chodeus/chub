import { fireEvent, render, screen, waitFor } from '@testing-library/react';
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
};
vi.mock('../../utils/api/media.js', () => ({ mediaAPI }));
vi.mock('../../contexts/ToastContext.jsx', () => ({ useToast: () => ({}) }));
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
