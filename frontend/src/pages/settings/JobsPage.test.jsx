import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { UIStateProvider } from '../../contexts/UIStateContext.jsx';
import { apiCore } from '../../utils/api/core.js';

const toast = { success: vi.fn(), error: vi.fn() };
vi.mock('../../contexts/ToastContext.jsx', () => ({ useToast: () => toast }));
vi.mock('../../hooks/useModuleEvents.js', () => ({ useModuleEvents: () => {} }));

const { JobsPage } = await import('./JobsPage.jsx');

const json = (body, status = 200) =>
    new Response(JSON.stringify(body), {
        status,
        headers: { 'content-type': 'application/json' },
    });

describe('JobsPage Retry', () => {
    beforeEach(() => {
        apiCore.cache.clear();
        vi.clearAllMocks();
    });
    afterEach(() => vi.unstubAllGlobals());

    it.each([
        ['queued', () => json({ success: true }), 'success'],
        ['refused', () => json({ success: false, message: 'cannot be retried' }, 400), 'error'],
    ])('shows the new status of an open job once its retry is %s', async (_answer, retry, kind) => {
        const received_at = '2026-12-26 10:00:00';
        const job = { id: 7, type: 'webhook', status: 'error', received_at, error: 'plex is down' };
        vi.stubGlobal(
            'fetch',
            vi.fn(async url => {
                const path = new URL(url, 'http://chub').pathname;
                if (path.endsWith('/jobs/7/retry')) {
                    Object.assign(job, { status: 'running', error: null });
                    return retry();
                }
                if (path.endsWith('/jobs/7')) return json({ success: true, data: { job } });
                if (path.endsWith('/jobs')) return json({ success: true, data: { jobs: [job] } });
                return json({ success: true, data: {} });
            })
        );
        render(
            <UIStateProvider>
                <JobsPage />
            </UIStateProvider>
        );

        fireEvent.click((await screen.findByRole('button', { name: 'Retry' })).closest('tr'));
        expect(await screen.findByText('status')).toBeInTheDocument();
        expect(screen.getAllByText('plex is down').length).toBeGreaterThan(0);

        fireEvent.click(screen.getByRole('button', { name: 'Retry' }));

        await waitFor(() => expect(toast[kind]).toHaveBeenCalledTimes(1));
        await waitFor(() =>
            expect(within(screen.getByRole('table')).getAllByText(/running/i)).toHaveLength(2)
        );
        expect(screen.queryByText('plex is down')).toBeNull();
        expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull();
    });
});
