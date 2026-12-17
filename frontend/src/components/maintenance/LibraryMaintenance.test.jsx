import { fireEvent, render, screen, within } from '@testing-library/react';

const mockAPI = {
    fetchOrphaned: vi.fn(),
    purgeOrphaned: vi.fn(),
    fetchIncompleteMetadata: vi.fn(),
};
vi.mock('../../utils/api/media.js', () => ({ mediaAPI: mockAPI }));
vi.mock('../../contexts/ToastContext.jsx', () => ({
    useToast: () => ({ error: vi.fn(), success: vi.fn(), info: vi.fn() }),
}));

const { LibraryMaintenance } = await import('./LibraryMaintenance.jsx');
const { UIStateProvider } = await import('../../contexts/UIStateContext.jsx');

const checkOrphans = async data => {
    mockAPI.fetchOrphaned.mockResolvedValue({ data });
    render(
        <UIStateProvider>
            <LibraryMaintenance />
        </UIStateProvider>
    );
    const [refresh] = screen.getAllByRole('button', { name: /Refresh check/ });
    fireEvent.click(refresh);
    return within(refresh.parentElement).findByText(/instances checked/);
};

describe('Orphaned cache rows', () => {
    it('names each instance it could not check', async () => {
        const checked = await checkOrphans({
            items: [],
            total: 0,
            instances_checked: ['radarr'],
            instances_unread: ['radarr_4k', 'sonarr'],
        });

        expect(checked).toHaveTextContent('0 orphaned · instances checked: radarr');
        expect(
            screen.getByText('Could not check: radarr_4k, sonarr (see the log)')
        ).toBeInTheDocument();
    });

    it('adds nothing when every instance was checked', async () => {
        await checkOrphans({
            items: [],
            total: 0,
            instances_checked: ['radarr'],
            instances_unread: [],
        });

        expect(screen.queryByText(/Could not check/)).not.toBeInTheDocument();
    });
});
