import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { UIStateProvider } from '../../contexts/UIStateContext.jsx';
import { formatDate } from '../../utils/datetime.js';

const answer = data => () => Promise.resolve({ data });
const applied = [
    { id: 1, title: 'Dune', resolved_type: 'movie', tmdb_id: 438631 },
    { id: 2, title: 'Queen', resolved_type: 'artist' },
    { id: 3, title: 'Jazz', resolved_type: 'album', parent_title: 'Freddie' },
];
const api = {
    fetchAppliedByStyle: vi.fn((style, { type }) => {
        const items = applied.filter(item => !type || item.resolved_type === type);
        return answer({ items, total: items.length })();
    }),
    fetchStatistics: vi.fn(answer({ poster_cache_count: 1 })),
    fetchUnmatchedDetails: vi.fn(answer({ summary: { grand_total: {} } })),
    fetchMatchedStats: vi.fn(answer({ matched_posters_stats: [] })),
    fetchGDriveStats: vi.fn(answer({ gdrive_stats: [] })),
    fetchLowResolutionPosters: vi.fn(width =>
        answer({ items: width === 1500 ? [{ id: 1, title: 'Dune', width: 1200 }] : [] })()
    ),
};
vi.mock('../../utils/api/posters.js', () => ({ postersAPI: api }));
vi.mock('../../contexts/ToastContext.jsx', () => ({ useToast: () => ({ success: () => {} }) }));

const PosterStatsPage = (await import('./PosterStatsPage.jsx')).default;

describe('PosterStatsPage', () => {
    it('keeps the low-resolution width through a statistics refresh', async () => {
        render(<PosterStatsPage />, { wrapper: UIStateProvider });
        fireEvent.change(await screen.findByRole('spinbutton'), { target: { value: '1500' } });
        expect(await screen.findByText('Dune')).toBeInTheDocument();

        let release;
        api.fetchStatistics.mockImplementationOnce(
            () => new Promise(resolve => (release = () => resolve({ data: {} })))
        );
        fireEvent.click(screen.getByRole('button', { name: 'Refresh statistics' }));
        expect(await screen.findByText('Loading statistics...')).toBeInTheDocument();
        release();

        expect(await screen.findByRole('spinbutton')).toHaveValue(1500);
        expect(await screen.findByText('Dune')).toBeInTheDocument();
        expect(api.fetchLowResolutionPosters).toHaveBeenLastCalledWith(1500, 100);
    });

    const openVariant = async byType => {
        api.fetchStatistics.mockImplementationOnce(
            answer({ applied_by_style: { CL2K: 2 }, applied_by_type: byType })
        );
        render(<PosterStatsPage />, { wrapper: UIStateProvider });
        fireEvent.click(await screen.findByText('CL2K'));
        await screen.findByText('Queen');
    };

    it('lists music under its own names and offers no TMDb request for it', async () => {
        await openVariant({ movie: 1, artist: 1 });

        expect(screen.getByText('by Freddie')).toBeInTheDocument();
        expect(screen.getAllByRole('button', { name: /Copy poster request/ })).toHaveLength(1);
        fireEvent.click(screen.getByRole('radio', { name: 'Artists' }));

        await waitFor(() => expect(screen.queryByText('Dune')).toBeNull());
        expect(screen.getByText('Queen')).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: /Copy poster request/ })).toBeNull();
        expect(screen.queryByRole('radio', { name: 'Albums' })).toBeNull();
        expect(screen.getByText(/^Pick movies or shows to request/)).toBeInTheDocument();
    });

    it('dates a drive by its last sync, and leaves the date out when none is recorded', async () => {
        const drive = { file_count: 5, size_bytes: 0, last_updated: '20261128' };
        const synced = '2026-12-27T12:00:00+00:00';
        api.fetchGDriveStats.mockImplementationOnce(
            answer({
                gdrive_stats: [
                    { ...drive, location: '/a', last_synced: synced },
                    { ...drive, location: '/b', file_count: 6, last_synced: null },
                ],
            })
        );
        render(<PosterStatsPage />, { wrapper: UIStateProvider });

        expect(await screen.findByText(`5 files · ${formatDate(synced)}`)).toBeInTheDocument();
        expect(screen.getByText('6 files')).toBeInTheDocument();
    });

    const tileOf = async label => (await screen.findByText(label)).parentElement;
    const renderWithTotals = grandTotal => {
        api.fetchUnmatchedDetails.mockImplementationOnce(
            answer({ summary: { grand_total: grandTotal } })
        );
        render(<PosterStatsPage />, { wrapper: UIStateProvider });
    };

    it('shows no match percentage for a library with nothing to match', async () => {
        renderWithTotals({ total: 0, unmatched: 0, percent_complete: 0 });

        await waitFor(async () =>
            expect(await tileOf('Unmatched')).toHaveTextContent('Unmatched0')
        );
        expect(await tileOf('Matched')).toHaveTextContent('Matched—');
    });

    it('does not read 100% matched with one item left', async () => {
        renderWithTotals({ total: 2465, unmatched: 1, percent_complete: (2464 / 2465) * 100 });

        await waitFor(async () =>
            expect(await tileOf('Matched')).toHaveTextContent('Matched99.9%')
        );
        expect(await tileOf('Unmatched')).toHaveTextContent(
            'Unmatched1library items with no poster'
        );
    });

    it('does not read 100% matched for a drive with one item left', async () => {
        const drive = { media_total: 2465, collections_matched: 0, collections_total: 0 };
        api.fetchMatchedStats.mockImplementationOnce(
            answer({
                matched_posters_stats: [
                    {
                        ...drive,
                        owner: 'Solen',
                        media_matched: 2464,
                        overall_matched: 2464,
                        overall_total: 2465,
                        overall_pct: 100.0,
                    },
                ],
            })
        );
        render(<PosterStatsPage />, { wrapper: UIStateProvider });

        expect((await screen.findByText('Overall')).parentElement).toHaveTextContent(
            'Overall99.9% matched'
        );
    });

    it('shows no match figures when they could not be read', async () => {
        api.fetchUnmatchedDetails.mockRejectedValueOnce(new Error('down'));
        render(<PosterStatsPage />, { wrapper: UIStateProvider });

        expect(await tileOf('Matched')).toHaveTextContent('Matched—');
        expect(await tileOf('Unmatched')).toHaveTextContent('Unmatched—');
    });

    it('offers no music filter to a library without music posters', async () => {
        await openVariant({ movie: 1 });
        expect(screen.getByRole('radio', { name: 'Movies' })).toBeInTheDocument();
        expect(screen.queryByRole('radio', { name: 'Artists' })).toBeNull();
    });
});
