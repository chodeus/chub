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
    ])('shows the new status of a job once its retry is %s', async (_answer, retry, kind) => {
        const job = { id: 7, type: 'webhook', status: 'error', received_at: '2026-12-26 10:00:00' };
        vi.stubGlobal(
            'fetch',
            vi.fn(async url => {
                const path = new URL(url, 'http://chub').pathname;
                if (path.endsWith('/jobs/7/retry')) {
                    job.status = 'running';
                    return retry();
                }
                if (path.endsWith('/jobs')) return json({ success: true, data: { jobs: [job] } });
                return json({ success: true, data: {} });
            })
        );
        render(
            <UIStateProvider>
                <JobsPage />
            </UIStateProvider>
        );

        fireEvent.click(await screen.findByRole('button', { name: 'Retry' }));

        await waitFor(() => expect(toast[kind]).toHaveBeenCalledTimes(1));
        expect(await within(screen.getByRole('table')).findByText(/running/i)).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull();
    });
});
