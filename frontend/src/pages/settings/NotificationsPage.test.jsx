import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { UIStateProvider } from '../../contexts/UIStateContext.jsx';
import { apiCore } from '../../utils/api/core.js';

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

describe('the types of message a destination gets', () => {
    beforeEach(() => apiCore.clearCache());
    afterEach(() => vi.unstubAllGlobals());

    const events = { success: true, nothing_to_report: true, failure: false };
    const type = name => screen.getByRole('button', { name });

    it('shows what is saved, and saves the one you turn off', async () => {
        const saved = {
            id: 'a',
            name: 'Films',
            method: 'discord',
            enabled: true,
            modules: [],
            events,
        };
        const puts = [];
        vi.stubGlobal(
            'fetch',
            vi.fn(async (_url, options) => {
                if (options?.method === 'PUT') puts.push(JSON.parse(options.body).events);
                return json({ success: true, data: { destinations: [saved] } });
            })
        );
        render(
            <UIStateProvider>
                <NotificationsPage />
            </UIStateProvider>
        );
        await screen.findByText('Films');
        const pressed = () =>
            ['Something to report', 'Nothing to report', 'Errors'].map(label =>
                type(new RegExp(label)).getAttribute('aria-pressed')
            );
        expect(pressed()).toEqual(['true', 'true', 'false']);

        fireEvent.click(type(/Nothing to report/));

        expect(pressed()).toEqual(['true', 'false', 'false']);
        await waitFor(() => expect(puts).toEqual([{ ...events, nothing_to_report: false }]));
    });
});
