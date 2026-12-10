import { useState } from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

const fetchLowResolutionPosters = vi.fn();
vi.mock('../../utils/api/posters.js', () => ({ postersAPI: { fetchLowResolutionPosters } }));
vi.mock('../../contexts/ToastContext.jsx', () => ({ useToast: () => ({}) }));

const LowResolutionPosters = (await import('./LowResolutionPosters.jsx')).default;

const Section = () => {
    const [threshold, setThreshold] = useState(1000);
    return <LowResolutionPosters threshold={threshold} onThresholdChange={setThreshold} />;
};

const poster = (id, title, width) => ({ id, title, width, file: `/posters/${title}.jpg` });
const answer = items => Promise.resolve({ data: { items } });

describe('LowResolutionPosters', () => {
    beforeEach(() => fetchLowResolutionPosters.mockReset());

    it('says when none are below the width and how sizes are read', async () => {
        fetchLowResolutionPosters.mockReturnValue(answer([]));
        render(<Section />);

        expect(
            await screen.findByText(
                'None found at this threshold. Each full Poster Renamerr run reads the sizes ' +
                    'of new or changed posters.'
            )
        ).toBeInTheDocument();
        expect(fetchLowResolutionPosters).toHaveBeenCalledWith(1000, 100);
    });

    it('lists the first 30 with their widths and counts the rest', async () => {
        const items = Array.from({ length: 31 }, (_, i) => poster(i + 1, `Title ${i + 1}`, 600));
        fetchLowResolutionPosters.mockReturnValue(answer(items));
        render(<Section />);

        const first = await screen.findByText('Title 1');
        expect(first.closest('div')).toHaveTextContent('warningTitle 1600px');
        expect(first.closest('div')).toHaveAttribute('title', '/posters/Title 1.jpg');
        expect(screen.getByText('Title 30')).toBeInTheDocument();
        expect(screen.queryByText('Title 31')).not.toBeInTheDocument();
        expect(screen.getByText('…and 1 more.')).toBeInTheDocument();
    });

    it('asks again at the width typed, never below 100', async () => {
        fetchLowResolutionPosters.mockImplementation(width =>
            answer(width === 1500 ? [poster(1, 'Dune', 1200)] : [])
        );
        render(<Section />);
        const input = await screen.findByRole('spinbutton');

        fireEvent.change(input, { target: { value: '1500' } });
        expect(await screen.findByText('Dune')).toBeInTheDocument();
        expect(fetchLowResolutionPosters).toHaveBeenLastCalledWith(1500, 100);

        fireEvent.change(input, { target: { value: '40' } });
        await waitFor(() => expect(fetchLowResolutionPosters).toHaveBeenLastCalledWith(100, 100));
        expect(input).toHaveValue(100);
    });
});
