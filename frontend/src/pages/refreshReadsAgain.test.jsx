/** Refresh, a run's status event and the job poll show the server's figures, through the real API client. */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { UIStateProvider } from '../contexts/UIStateContext.jsx';
import { apiCore } from '../utils/api/core.js';
import { clearStreamToken } from '../utils/api/streamAuth.js';

const toast = { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() };
vi.mock('../contexts/ToastContext.jsx', () => ({ useToast: () => toast }));
const { default: DashboardPage } = await import('./DashboardPage.jsx');
const { default: JobsPage } = await import('./settings/JobsPage.jsx');
const { default: PosterStatsPage } = await import('./poster/PosterStatsPage.jsx');
const { WebhooksPage } = await import('./settings/WebhooksPage.jsx');

let answers;
let down;
let stream;

beforeEach(() => {
    vi.clearAllMocks();
    apiCore.clearCache();
    clearStreamToken();
    answers = {};
    down = [];
    stream = null;
    vi.stubGlobal(
        'fetch',
        vi.fn(async url => {
            const path = new URL(url, 'http://chub').pathname.replace('/api', '');
            const failed = down.includes(path);
            const body = failed ? { message: 'db locked' } : { data: answers[path] ?? {} };
            return new Response(JSON.stringify({ success: !failed, ...body }), {
                status: failed ? 500 : 200,
                headers: { 'content-type': 'application/json' },
            });
        })
    );
    vi.stubGlobal(
        'EventSource',
        class {
            constructor() {
                stream = this;
            }
            close() {}
        }
    );
});
afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
});

const open = Page =>
    render(
        <MemoryRouter>
            <UIStateProvider>
                <Page />
            </UIStateProvider>
        </MemoryRouter>
    );
const press = name => fireEvent.click(screen.getByRole('button', { name }));
const send = status =>
    act(async () => {
        const event = { event: 'status_change', module: 'nohl', status };
        stream.onmessage({ data: JSON.stringify(event) });
    });

describe('Dashboard', () => {
    const setRunning = running => {
        answers['/modules'] = { modules: [{ name: 'nohl', running }] };
    };

    it('follows a run from its start to its end', async () => {
        setRunning(false);
        open(DashboardPage);
        expect(await screen.findByText('Idle')).toBeInTheDocument();
        await waitFor(() => expect(stream).not.toBeNull());

        setRunning(true);
        await send('running');
        expect(await screen.findByText('1 running')).toBeInTheDocument();

        setRunning(false);
        await send('success');
        expect(await screen.findByText('Idle')).toBeInTheDocument();
    });

    it('shows a run that ends while the read from its start is still open', async () => {
        setRunning(false);
        open(DashboardPage);
        await screen.findByText('Idle');
        await waitFor(() => expect(stream).not.toBeNull());

        setRunning(true);
        const real = fetch.getMockImplementation();
        const early = await real('/api/modules');
        let release;
        fetch.mockImplementation(url =>
            url.endsWith('/modules') && !release
                ? new Promise(resolve => (release = () => resolve(early)))
                : real(url)
        );
        await send('running');
        setRunning(false);
        await send('success');
        await act(async () => release());

        expect(screen.getByText('Idle')).toBeInTheDocument();
    });

    it('reads again on Refresh', async () => {
        setRunning(false);
        open(DashboardPage);
        await screen.findByText('Idle');

        setRunning(true);
        press(/Refresh$/);

        expect(await screen.findByText('1 running')).toBeInTheDocument();
    });
});

it('Jobs shows a finished job at the next poll, and keeps its rows while it reads', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const job = { id: 7, type: 'webhook', status: 'running', received_at: '2026-12-26 10:00:00' };
    answers['/jobs'] = { jobs: [job] };
    answers['/jobs/stats'] = { status_counts: { running: 1 } };
    open(JobsPage);
    const row = () => screen.getByText('#7').closest('tr');
    await waitFor(() => expect(row()).toHaveTextContent('running'));
    await waitFor(() => expect(screen.getByText('RUNNING').parentElement).toHaveTextContent('1'));

    answers['/jobs'] = { jobs: [{ ...job, status: 'success' }] };
    const real = fetch.getMockImplementation();
    const held = [];
    fetch.mockImplementation(url => new Promise(resolve => held.push(() => resolve(real(url)))));
    await act(async () => vi.advanceTimersByTime(3000));
    expect(held).toHaveLength(2);
    expect(row()).toHaveTextContent('running');

    await act(async () => held.forEach(release => release()));
    await waitFor(() => expect(row()).toHaveTextContent('success'));
});

const setStatistics = matched => {
    const owners = [{ owner: 'Solen', media_matched: matched, media_total: 90 }];
    answers['/posters/matched/stats'] = { matched_posters_stats: owners };
    const items = title => ({ items: [{ id: 1, title, width: 500 }], total: 1 });
    answers['/posters/low-resolution'] = items(`Film ${matched}`);
    answers['/posters/stats'] = { applied_by_style: { CL2K: 1 } };
    answers['/posters/applied'] = items(`Show ${matched}`);
};
const setWebhooks = total => {
    answers['/webhooks/wiring'] = { poster_add_path: `/api/hook/${total}` };
    answers['/jobs/webhook-origins'] = { total, by_status: { success: total }, by_origin: [] };
};

describe.each([
    {
        page: 'Statistics',
        Page: PosterStatsPage,
        set: setStatistics,
        button: 'Refresh statistics',
        start: async () => fireEvent.click(await screen.findByText('CL2K')),
        shown: n => [`${n}/90`, `Film ${n}`, `Show ${n}`],
        failing: '/posters/matched/stats',
        done: 'Statistics refreshed',
        failed: 'Not every figure could be refreshed. Some may be out of date.',
    },
    {
        page: 'Webhooks',
        Page: WebhooksPage,
        set: setWebhooks,
        button: 'Refresh webhook status',
        start: () => {},
        shown: n => [`Total ${n} · success: ${n}`, `${window.location.origin}/api/hook/${n}`],
        failing: '/jobs/webhook-origins',
        done: 'Webhook status refreshed',
        failed: 'The webhook status could not be refreshed. It may be out of date.',
    },
])('$page: Refresh', ({ Page, set, button, start, shown, failing, done, failed }) => {
    const see = async n => {
        for (const text of shown(n)) expect(await screen.findByText(text)).toBeInTheDocument();
    };

    it('shows the new figures, and only then says so', async () => {
        set(3);
        open(Page);
        await start();
        await see(3);

        set(4);
        press(button);
        expect(toast.success).not.toHaveBeenCalled();

        await see(4);
        await waitFor(() => expect(toast.success).toHaveBeenCalledExactlyOnceWith(done));
    });

    it('says when a read failed, and keeps the old figures', async () => {
        set(3);
        open(Page);
        await start();
        await see(3);

        down = [failing];
        press(button);

        await waitFor(() => expect(toast.error).toHaveBeenCalledExactlyOnceWith(failed));
        expect(toast.success).not.toHaveBeenCalled();
        await see(3);
    });
});
