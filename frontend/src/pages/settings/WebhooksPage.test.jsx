import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { expect, it, vi } from 'vitest';

const row = { status: 'connected', drift_fields: [], error: null, foreign_webhook: null };

vi.mock('../../contexts/ToastContext.jsx', () => ({
    useToast: () => ({ success: vi.fn(), error: vi.fn() }),
}));
vi.mock('../../utils/api/webhooks.js', () => ({
    webhooksAPI: {
        getWiring: async () => ({ data: {} }),
        getWebhookOrigins: async () => ({ data: {} }),
        getProvisionStatus: async () => ({
            data: {
                instances: [
                    { ...row, name: 'Music', type: 'lidarr', note: 'CHUB ignores its webhooks' },
                    { ...row, name: 'Films', type: 'radarr', note: null },
                ],
            },
        }),
    },
}));

const { WebhooksPage } = await import('./WebhooksPage.jsx');

it('says on the row of a connected Lidarr that its webhooks are ignored', async () => {
    render(<WebhooksPage />, { wrapper: MemoryRouter });
    const note = await screen.findByText('CHUB ignores its webhooks');
    expect(note.closest('tr')).toHaveTextContent('Music');
    expect(screen.getAllByText('Connected')).toHaveLength(2);
});
