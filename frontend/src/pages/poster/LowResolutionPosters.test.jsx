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
    beforeEach(() => {
        fetchLowResolutionPosters.mockReset();
    });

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

    it('waits without saying none found before the first answer', async () => {
        fetchLowResolutionPosters.mockReturnValue(new Promise(() => {}));
        render(<Section />);

        expect(await screen.findByText('Loading…')).toBeInTheDocument();
        expect(screen.queryByText(/None found/)).not.toBeInTheDocument();
    });

    it('waits without saying none found while a new width is asked for', async () => {
        fetchLowResolutionPosters.mockImplementation(width =>
            width === 1500 ? new Promise(() => {}) : answer([])
        );
        render(<Section />);
        expect(await screen.findByText(/None found/)).toBeInTheDocument();

        fireEvent.change(screen.getByRole('spinbutton'), { target: { value: '1500' } });

        expect(await screen.findByText('Loading…')).toBeInTheDocument();
        expect(screen.queryByText(/None found/)).not.toBeInTheDocument();
    });

    it('names the failure instead of saying none found', async () => {
        fetchLowResolutionPosters.mockRejectedValue(new Error('Server error 500'));
        render(<Section />);

        expect(
            await screen.findByText('Could not load low-resolution posters: Server error 500')
        ).toBeInTheDocument();
        expect(screen.queryByText(/None found/)).not.toBeInTheDocument();
    });

    it('replaces the last list with the failure when a new width fails', async () => {
        fetchLowResolutionPosters.mockImplementation(width =>
            width === 1500 ? Promise.reject(new Error('boom')) : answer([poster(1, 'Dune', 600)])
        );
        render(<Section />);
        expect(await screen.findByText('Dune')).toBeInTheDocument();

        fireEvent.change(screen.getByRole('spinbutton'), { target: { value: '1500' } });

        expect(
            await screen.findByText('Could not load low-resolution posters: boom')
        ).toBeInTheDocument();
        expect(screen.queryByText('Dune')).not.toBeInTheDocument();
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
