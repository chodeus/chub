/** The Stuck Downloads page through the real queueAPI and apiCore: only fetch is faked. */
import { render, screen, fireEvent, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { ToastProvider } from '../../contexts/ToastContext.jsx';
import { UIStateProvider } from '../../contexts/UIStateContext.jsx';
import { fakeFetch, json, reply } from '../../test/nestarrKit.jsx';
import StuckDownloadsPage from './StuckDownloadsPage.jsx';

fakeFetch();

const ROUTE = 'GET /api/queue/stuck';
const download = (id, status, fields) => ({
    id,
    status,
    instance: 'radarr_main (Radarr)',
    title: `Download ${id}`,
    reason: `reason ${id}`,
    messages: [],
    ...fields,
});
const answer = data =>
    json(200, {
        success: true,
        data: {
            downloads: [],
            read: ['radarr_main (Radarr)'],
            unread: [],
            unusable: [],
            instances_selected: true,
            dry_run: true,
            ...data,
        },
    });
const open = () =>
    render(
        <MemoryRouter>
            <UIStateProvider>
                <ToastProvider>
                    <StuckDownloadsPage />
                </ToastProvider>
            </UIStateProvider>
        </MemoryRouter>
    );
const section = async title =>
    (await screen.findByRole('heading', { level: 2, name: title })).closest('section');

describe('Stuck Downloads', () => {
    it('groups the downloads by what they need, each with its reason and what the *arr says', async () => {
        reply(
            ROUTE,
            answer({
                downloads: [
                    download(1, 'would_move'),
                    download(2, 'waiting'),
                    download(3, 'needs_you', { messages: ['Not an upgrade', 'Sample'] }),
                    download(4, 'failed'),
                    download(5, 'needs_you', { instance: 'lidarr_main (Lidarr)' }),
                ],
            })
        );
        open();

        const needsYou = await section('Needs You');
        const rows = within(needsYou)
            .getAllByRole('listitem')
            .map(row => row.textContent);
        expect(rows).toEqual([
            'Download 3radarr_main (Radarr)reason 3Not an upgradeSample',
            'Download 5lidarr_main (Lidarr)reason 5',
        ]);
        expect(
            screen.getAllByRole('heading', { level: 2 }).map(heading => heading.textContent)
        ).toEqual(['Needs You', 'Could Not Check', 'Not Needed', 'Waiting']);
        expect(within(await section('Not Needed')).getAllByRole('listitem')).toHaveLength(1);
        expect(within(await section('Waiting')).getAllByRole('listitem')).toHaveLength(1);
        expect(within(await section('Could Not Check')).getAllByRole('listitem')).toHaveLength(1);
    });

    it.each([
        [true, /Dry Run is on, so a Queue Cleanarr run only lists these/],
        [false, /A Queue Cleanarr run moves these out of the queue/],
    ])('says what a run does with them when dry_run is %s', async (dryRun, text) => {
        reply(ROUTE, answer({ downloads: [download(1, 'would_move')], dry_run: dryRun }));
        open();

        expect(within(await section('Not Needed')).getByText(text)).toBeInTheDocument();
    });

    it('names an instance whose queue went unread, and the one that has nothing stuck', async () => {
        reply(ROUTE, answer({ unread: ['radarr_4k'] }));
        open();

        expect(
            await screen.findByText(/radarr_4k: the queue could not be read/)
        ).toBeInTheDocument();
        expect(screen.getByText('No stuck downloads in radarr_main (Radarr).')).toBeInTheDocument();
    });

    it('names a picked instance that is disabled or gone beside the downloads of another', async () => {
        reply(ROUTE, answer({ unusable: ['radarr_old'], downloads: [download(1, 'needs_you')] }));
        open();

        expect(
            await screen.findByText(/radarr_old: picked, but disabled or no longer configured/)
        ).toBeInTheDocument();
        expect(screen.getByText('Download 1')).toBeInTheDocument();
    });

    it('says so when nothing is stuck', async () => {
        reply(ROUTE, answer({}));
        open();

        expect(
            await screen.findByText('No stuck downloads in radarr_main (Radarr).')
        ).toBeInTheDocument();
    });

    it('links to the settings when no instance is picked', async () => {
        reply(ROUTE, answer({ instances_selected: false }));
        open();

        expect(
            await screen.findByRole('link', { name: 'Queue Cleanarr settings' })
        ).toHaveAttribute('href', '/settings/modules/queue_cleanarr');
        expect(screen.queryByText(/No stuck downloads/)).not.toBeInTheDocument();
    });

    it('does not call a queue empty when none was read', async () => {
        reply(ROUTE, answer({ read: [] }));
        open();

        expect(await screen.findByText(/No queue was read/)).toBeInTheDocument();
        expect(screen.queryByText(/No stuck downloads/)).not.toBeInTheDocument();
    });

    it('reads the queues again on Refresh, and marks the old list when that read fails', async () => {
        reply(ROUTE, answer({ downloads: [download(1, 'needs_you')] }));
        open();
        await section('Needs You');

        reply(ROUTE, answer({ downloads: [download(2, 'needs_you')] }));
        fireEvent.click(screen.getByRole('button', { name: /Refresh/ }));
        expect(await screen.findByText('Download 2')).toBeInTheDocument();
        expect(screen.queryByText('Download 1')).not.toBeInTheDocument();

        reply(ROUTE, json(500, { success: false, message: 'Internal server error' }));
        fireEvent.click(screen.getByRole('button', { name: /Refresh/ }));
        expect(await screen.findByText(/this list may be out of date/)).toBeInTheDocument();
        expect(screen.getByText('Download 2')).toBeInTheDocument();
    });

    it('says the queues could not be read when the first read fails', async () => {
        reply(ROUTE, json(500, { success: false, message: 'Internal server error' }));
        open();

        expect(await screen.findByText('The queues could not be read.')).toBeInTheDocument();
        expect(screen.queryByText(/No stuck downloads/)).not.toBeInTheDocument();
    });
});
