/** Refresh, a run's status event and the job poll show the server's figures, through the real API client. */
import {
    act,
    fireEvent,
    render,
    renderHook,
    screen,
    waitFor,
    within,
} from '@testing-library/react';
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
const { usePlexBundleScan } = await import('./poster/usePlexBundleScan.js');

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
/** Sent, and past the wait of useModuleEvents for the rest of its burst. */
const send = status =>
    act(async () => {
        const event = { event: 'status_change', module: 'nohl', status };
        stream.onmessage({ data: JSON.stringify(event) });
        await new Promise(resolve => setTimeout(resolve, 150));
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

    it('opens, runs and cancels the module of the row that is pressed', async () => {
        const modules = ['nohl', 'tagarr', 'labelarr'].map(name => ({ name }));
        answers['/modules'] = { modules };
        answers['/modules/run-states'] = { tagarr: { status: 'running', job_id: 5 } };
        const block = { label: 'weekly', schedule: 'daily(11:00)' };
        answers['/schedule'] = {
            schedule: { labelarr: 'daily(09:00)' },
            schedule_blocks: { nohl: [block], tagarr: [block] },
        };
        open(DashboardPage);

        const nohl = (await screen.findByText('Nohl')).closest('.grid');
        expect(nohl).toHaveTextContent(/MANUALManual——Run$/);
        fireEvent.click(nohl);
        expect(screen.getAllByText('weekly')).toHaveLength(1);
        fireEvent.click(within(nohl).getByRole('button', { name: 'Run' }));
        press(/Run now$/);
        press('Running');

        const sent = () => fetch.mock.calls.map(([url, init]) => `${init.method} ${url}`);
        await waitFor(() =>
            expect(sent().filter(call => /^(POST|DELETE) .*modules/.test(call))).toEqual([
                'POST /api/modules/nohl/execute',
                'DELETE /api/modules/tagarr/execution/5',
            ])
        );
    });
});

describe('Dashboard reachability', () => {
    const check = (...statuses) => {
        const snapshots = statuses.map((status, i) => ({ instance_name: `plex${i}`, status }));
        answers['/system/health/snapshots'] = { snapshots };
    };
    beforeEach(() => {
        answers['/instances'] = { plex: { plex0: { enabled: true }, plex1: { enabled: true } } };
        check('healthy', 'unhealthy');
    });

    it('follows an instance that answers again, at the next tick', async () => {
        vi.useFakeTimers({ shouldAdvanceTime: true });
        open(DashboardPage);
        expect(await screen.findByText('1/2')).toBeInTheDocument();

        check('healthy', 'healthy');
        await act(async () => vi.advanceTimersByTimeAsync(30_000));

        expect(await screen.findByText('2/2')).toBeInTheDocument();
    });

    it('is read again on Refresh', async () => {
        open(DashboardPage);
        await screen.findByText('1/2');

        check('healthy', 'healthy');
        press(/Refresh$/);

        expect(await screen.findByText('2/2')).toBeInTheDocument();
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

it('Jobs shows each answer when the server takes longer than a poll', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const job = { id: 7, type: 'webhook', status: 'running', received_at: '2026-12-26 10:00:00' };
    answers['/jobs'] = { jobs: [job] };
    answers['/jobs/stats'] = { status_counts: { running: 1 } };
    open(JobsPage);
    const row = () => screen.getByText('#7').closest('tr');
    await waitFor(() => expect(row()).toHaveTextContent('running'));
    await waitFor(() => expect(screen.getByText('RUNNING').parentElement).toHaveTextContent('1'));

    const real = fetch.getMockImplementation();
    fetch.mockImplementation(async url => {
        const answer = await real(url);
        await new Promise(resolve => setTimeout(resolve, 4000));
        return answer;
    });
    answers['/jobs'] = { jobs: [{ ...job, status: 'success' }] };
    for (let i = 0; i < 8; i += 1) await act(async () => vi.advanceTimersByTimeAsync(1000));

    expect(row()).toHaveTextContent('success');
});

it('Poster Cleanarr lists every page of the latest scan', async () => {
    const real = fetch.getMockImplementation();
    let scan = 'old';
    fetch.mockImplementation(async url => {
        const { pathname, searchParams } = new URL(url, 'http://chub');
        if (pathname.endsWith('/by-media')) {
            const bundle_path = `${scan} ${searchParams.get('offset')}`;
            answers['/posters/plex-metadata/by-media'] = { total: 600, bundles: [{ bundle_path }] };
        }
        return real(url);
    });
    const listed = async () => {
        const { result, unmount } = renderHook(() => usePlexBundleScan());
        await waitFor(() => expect(result.current.bundles).toHaveLength(2));
        unmount();
        return result.current.bundles.map(b => b.bundle_path);
    };
    expect(await listed()).toEqual(['old 0', 'old 500']);

    scan = 'new';
    expect(await listed()).toEqual(['new 0', 'new 500']);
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

it('Statistics says when the posters of a variant could not be read again', async () => {
    setStatistics(3);
    open(PosterStatsPage);
    fireEvent.click(await screen.findByText('CL2K'));
    expect(screen.queryByText('No matched media for this variant/type.')).toBeNull();
    expect(await screen.findByText('Show 3')).toBeInTheDocument();

    down = ['/posters/applied'];
    press('Refresh statistics');

    const line = await screen.findByText('Could not load the posters of this variant: db locked');
    expect(screen.queryByText('No matched media for this variant/type.')).toBeNull();
    expect(line.parentElement).not.toHaveTextContent('0 items');
});

it('Webhooks reports no failure when a second button reads the callers again', async () => {
    setWebhooks(3);
    open(WebhooksPage);
    await screen.findByText('Total 3 · success: 3');

    setWebhooks(4);
    press('Refresh webhook status');
    press('Refresh recent callers');

    await screen.findByText('Total 4 · success: 4');
    await waitFor(() =>
        expect(toast.success).toHaveBeenCalledExactlyOnceWith('Webhook status refreshed')
    );
    expect(toast.error).not.toHaveBeenCalled();
});
