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
        const payload = JSON.stringify({
            webhook_data: {
                eventType: 'Download',
                series: { title: 'Long Winter', year: 2016 },
                episodes: [{ seasonNumber: 5, episodeNumber: 1 }],
            },
        });
        const failed = { status: 'error', error: 'plex is down' };
        const job = { id: 7, type: 'webhook', received_at, payload, ...failed };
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
        expect(await screen.findByText('Long Winter (2016) S05E01')).toBeInTheDocument();
        expect(await screen.findByText('plex is down')).toBeInTheDocument();

        fireEvent.click(screen.getByRole('button', { name: 'Retry' }));

        await waitFor(() => expect(toast[kind]).toHaveBeenCalledTimes(1));
        await waitFor(() =>
            expect(within(screen.getByRole('table')).getByText('running')).toBeInTheDocument()
        );
        await waitFor(() => expect(screen.queryByText('plex is down')).toBeNull());
        expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull();
    });
});

describe('JobsPage without jobs', () => {
    beforeEach(() => {
        apiCore.cache.clear();
        vi.stubGlobal(
            'fetch',
            vi.fn(async () => json({ success: true, data: { jobs: [] } }))
        );
    });
    afterEach(() => vi.unstubAllGlobals());

    it.each([
        ['All', 'No jobs found'],
        ['Error', 'No jobs found with status "error"'],
        ['Webhook', 'No webhook jobs found'],
    ])('says what the %s tab has none of', async (tab, text) => {
        render(
            <UIStateProvider>
                <JobsPage />
            </UIStateProvider>
        );

        fireEvent.click(await screen.findByRole('button', { name: tab }));

        expect(await screen.findByText(text)).toBeInTheDocument();
    });
});

it('JobsPage says when the jobs could not be loaded, and lists them once they can be', async () => {
    apiCore.cache.clear();
    let readable = false;
    vi.stubGlobal(
        'fetch',
        vi.fn(async url => {
            if (!new URL(url, 'http://chub').pathname.endsWith('/jobs')) return json({ data: {} });
            return readable
                ? json({ success: true, data: { jobs: [] } })
                : json({ success: false, message: 'db locked' }, 500);
        })
    );
    render(
        <UIStateProvider>
            <JobsPage />
        </UIStateProvider>
    );
    expect(await screen.findByRole('alert')).toHaveTextContent('The jobs could not be loaded.');
    expect(screen.queryByText(/No .*jobs found/)).toBeNull();

    readable = true;
    fireEvent.click(screen.getByRole('button', { name: 'Webhook' }));

    expect(await screen.findByText('No webhook jobs found')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
    vi.unstubAllGlobals();
});

it('JobsPage keeps its rows when a refresh fails, but not under another tab', async () => {
    apiCore.cache.clear();
    let readable = true;
    const job = { id: 7, type: 'webhook', status: 'success', received_at: '2026-12-26 10:00:00' };
    vi.stubGlobal(
        'fetch',
        vi.fn(async url => {
            if (!new URL(url, 'http://chub').pathname.endsWith('/jobs')) return json({ data: {} });
            return readable
                ? json({ success: true, data: { jobs: [job] } })
                : json({ success: false, message: 'db locked' }, 500);
        })
    );
    render(
        <UIStateProvider>
            <JobsPage />
        </UIStateProvider>
    );
    expect(await screen.findByText('#7')).toBeInTheDocument();

    readable = false;
    apiCore.cache.clear();
    fireEvent.click(screen.getByRole('button', { name: 'Refresh jobs' }));

    expect(await screen.findByRole('alert')).toHaveTextContent(
        'The jobs could not be refreshed. This list may be out of date.'
    );
    expect(screen.getByText('#7')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Error' }));

    expect(await screen.findByText('The jobs could not be loaded.')).toBeInTheDocument();
    expect(screen.queryByText('#7')).toBeNull();
    vi.unstubAllGlobals();
});

it.each([
    ['phone', 400],
    ['desktop', 1280],
])(
    'JobsPage names the item of a webhook and of its retry in their rows on a %s',
    async (_device, innerWidth) => {
        apiCore.cache.clear();
        vi.stubGlobal('innerWidth', innerWidth);
        const movie = { title: 'Harbor', year: 2025 };
        const payloads = {
            webhook: { webhook_data: { eventType: 'MovieAdded', movie } },
            poster_rename: { media_items: [movie] },
        };
        const jobs = Object.entries(payloads).map(([type, payload], id) => ({
            id,
            type,
            status: 'success',
            payload: JSON.stringify(payload),
        }));
        vi.stubGlobal(
            'fetch',
            vi.fn(async () => json({ success: true, data: { jobs } }))
        );
        render(
            <UIStateProvider>
                <JobsPage />
            </UIStateProvider>
        );

        expect(await screen.findAllByText('Harbor (2025)')).toHaveLength(2);
        expect(screen.queryAllByRole('table')).toHaveLength(innerWidth < 768 ? 0 : 1);
        vi.unstubAllGlobals();
    }
);

it('JobsPage lists and opens its jobs when a webhook sent objects in place of text', async () => {
    apiCore.cache.clear();
    const odd = { toString: 0 };
    const hook = (id, webhook_data) => ({
        id,
        type: 'webhook',
        status: 'success',
        payload: JSON.stringify({ webhook_data: { eventType: 'Download', ...webhook_data } }),
    });
    const sender = { instanceName: odd, downloadClient: odd };
    const jobs = [
        hook(1, { movie: { title: odd }, ...sender }),
        hook(2, { artist: { name: odd }, album: { title: 'Low Tide' }, ...sender }),
        hook(3, {
            series: { title: 'Long Winter', year: odd },
            episodes: [{ seasonNumber: odd, episodeNumber: 1 }],
            episodeFile: { size: odd },
            ...sender,
        }),
        hook(4, { movie: { title: 'Harbor: Dawn', year: 0 } }),
    ];
    vi.stubGlobal(
        'fetch',
        vi.fn(async url => {
            const path = new URL(url, 'http://chub').pathname;
            const job = jobs.find(({ id }) => path.endsWith(`/jobs/${id}`));
            return json({ success: true, data: job ? { job } : { jobs } });
        })
    );
    render(
        <UIStateProvider>
            <JobsPage />
        </UIStateProvider>
    );

    expect(await screen.findByText('Low Tide')).toBeInTheDocument();
    expect(screen.getByText('Harbor: Dawn')).toBeInTheDocument();
    fireEvent.click(screen.getByText('Long Winter S00E01').closest('tr'));

    expect(await screen.findByText('Sonarr imported S00E01')).toBeInTheDocument();
    vi.unstubAllGlobals();
});
