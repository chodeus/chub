import { fireEvent, render, screen } from '@testing-library/react';
import { UIStateProvider } from '../../contexts/UIStateContext.jsx';

const answer = data => () => Promise.resolve({ data });
const api = {
    fetchStatistics: vi.fn(answer({ poster_cache_count: 1 })),
    fetchUnmatchedDetails: answer({ summary: { grand_total: {} } }),
    fetchMatchedStats: answer({ matched_posters_stats: [] }),
    fetchGDriveStats: answer({ gdrive_stats: [] }),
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
});
