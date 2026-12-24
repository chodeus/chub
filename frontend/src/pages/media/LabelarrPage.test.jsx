/** "Sync now" runs the Labelarr module; a mapping can name an instance of any *arr type. */
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';

const modules = {
    fetchRunStates: vi.fn(() => Promise.resolve({ data: { labelarr: { status: 'idle' } } })),
    runModule: vi.fn(),
};
const toast = { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() };

vi.mock('../../utils/api/modules.js', () => ({ modulesAPI: modules }));
const config = {
    fetchConfig: vi.fn(() =>
        Promise.resolve({ data: { labelarr: { mappings: [] }, instances: {} } })
    ),
    updateConfig: vi.fn(),
};
vi.mock('../../utils/api/config.js', () => ({ configAPI: config }));
vi.mock('../../utils/api', () => ({
    instancesAPI: { fetchPlexLibraries: vi.fn(() => Promise.resolve({ data: [] })) },
}));
vi.mock('../../contexts/ToastContext.jsx', () => ({ useToast: () => toast }));
vi.mock('../../contexts/ConfirmContext.jsx', () => ({ useConfirm: () => vi.fn() }));

const { default: LabelarrPage } = await import('./LabelarrPage.jsx');

const syncNow = async () => {
    render(<LabelarrPage />);
    fireEvent.click(await screen.findByRole('button', { name: /sync now/i }));
};

describe('LabelarrPage Sync now', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it('queues a Labelarr module run', async () => {
        modules.runModule.mockResolvedValue({ data: { job_id: 1 } });

        await syncNow();

        await waitFor(() => expect(modules.runModule).toHaveBeenCalledWith('labelarr'));
        await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Label sync queued'));
    });

    it('says so when the module is disabled', async () => {
        modules.runModule.mockResolvedValue({ data: { disabled: true } });

        await syncNow();

        await waitFor(() =>
            expect(toast.error).toHaveBeenCalledWith(
                'Labelarr is disabled — enable it on the Modules page first'
            )
        );
        expect(toast.success).not.toHaveBeenCalled();
    });
});

it('lists every *arr instance for a mapping, and shows the one it has', async () => {
    config.fetchConfig.mockResolvedValueOnce({
        data: {
            labelarr: { mappings: [{ app_instance: 'Music', labels: ['live'] }] },
            instances: { radarr: { Films: {} }, sonarr: { TV: {} }, lidarr: { Music: {} } },
        },
    });
    render(<LabelarrPage />);
    fireEvent.click(await screen.findByRole('button', { name: /Music.*live/ }));

    const picker = screen.getByLabelText('ARR instance');
    expect(picker).toHaveValue('Music');
    expect(
        within(picker)
            .getAllByRole('option')
            .map(o => o.textContent)
    ).toEqual(['Select instance…', 'Films (radarr)', 'TV (sonarr)', 'Music (lidarr)']);
});
