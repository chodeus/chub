import { render, screen, fireEvent } from '@testing-library/react';
import { UIStateProvider } from '../../contexts/UIStateContext.jsx';

const toast = { success: vi.fn(), error: vi.fn() };
vi.mock('../../contexts/ToastContext.jsx', () => ({ useToast: () => toast }));

const { NotificationsPage } = await import('./NotificationsPage.jsx');

const json = (body, status = 200) =>
    new Response(JSON.stringify(body), {
        status,
        headers: { 'content-type': 'application/json' },
    });

describe('NotificationsPage that fails to load', () => {
    afterEach(() => vi.unstubAllGlobals());

    it('loads after Retry', async () => {
        const saved = { id: 'a', name: 'Movies channel', method: 'discord', enabled: true };
        let down = true;
        // Only HTTP and toasts are faked; the page and apiCore are real.
        vi.stubGlobal(
            'fetch',
            vi.fn(async () =>
                down
                    ? json({ success: false, message: 'down' }, 500)
                    : json({ success: true, data: { destinations: [saved] } })
            )
        );
        render(
            <UIStateProvider>
                <NotificationsPage />
            </UIStateProvider>
        );
        await screen.findByText(/Error loading notifications/);
        down = false;

        fireEvent.click(screen.getByRole('button', { name: 'Retry' }));

        expect(await screen.findByText('Movies channel')).toBeInTheDocument();
    });
});
