import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { JobDetail } from './JobDetail.jsx';

const toast = { success: vi.fn(), error: vi.fn() };
vi.mock('../../contexts/ToastContext.jsx', () => ({ useToast: () => toast }));

const phase = (started_at, rest) => ({ name: 'sync', started_at, ...rest });

it('shows a phase that ran twice in one job as two rows, each with its own time', () => {
    const errors = vi.spyOn(console, 'error').mockImplementation(() => {});
    const phases = [
        phase('2026-12-26T10:00:00Z', { status: 'success', duration_s: 5 }),
        phase('2026-12-26T10:01:00Z', { status: 'running' }),
    ];

    render(<JobDetail detail={{ phases }} now={Date.parse('2026-12-26T10:02:30Z')} />);

    expect(screen.getAllByText('sync')).toHaveLength(2);
    expect(screen.getByText('5s')).toBeInTheDocument();
    expect(screen.getByText('1m 30s')).toBeInTheDocument();
    // React logs an error when two rows share a key.
    expect(errors).not.toHaveBeenCalled();
    errors.mockRestore();
});

const open = ({ payload = {}, result = null, ...job }) =>
    render(
        <JobDetail
            detail={{
                id: 1,
                status: 'success',
                payload: JSON.stringify(payload),
                result: result && JSON.stringify(result),
                ...job,
            }}
            now={0}
        />
    );

const webhook = (webhook_data, result) =>
    open({ type: 'webhook', payload: { webhook_data }, result });

const movie = { title: 'Harbor: Dawn', year: 2025 };
const series = { title: 'Long Winter', year: 2016 };
const file = (quality, releaseGroup, size) => ({ quality, releaseGroup, size });

describe('a webhook job', () => {
    it('says what was imported', () => {
        webhook(
            {
                eventType: 'Download',
                instanceName: 'radarr-uhd',
                movie,
                movieFile: file('Remux-2160p', 'GROUP', 53962137269),
                isUpgrade: true,
                deletedFiles: [file('WEBDL-2160p', 'OTHER', 1)],
                downloadClient: 'SABnzbd',
            },
            { message: 'Webhook processed successfully: Harbor: Dawn (retry queued)' }
        );

        for (const text of [
            'Harbor: Dawn (2025)',
            'radarr-uhd imported an upgrade of the movie: WEBDL-2160p → Remux-2160p',
            'Remux-2160p · GROUP · 50.3 GB · SABnzbd',
            'Webhook processed successfully: Harbor: Dawn (retry queued)',
        ])
            expect(screen.getByText(text)).toBeInTheDocument();
    });

    it.each([
        [
            'one episode',
            {
                eventType: 'Download',
                series,
                episodes: [{ seasonNumber: 5, episodeNumber: 1, title: 'First Frost' }],
                episodeFile: file('WEBDL-1080p', 'GROUP', 1024 ** 3),
            },
            ['Sonarr imported S05E01 First Frost', 'WEBDL-1080p · GROUP · 1.0 GB'],
        ],
        [
            'a season',
            {
                eventType: 'Download',
                series,
                episodes: [1, 2].map(episodeNumber => ({ seasonNumber: 5, episodeNumber })),
                episodeFiles: [
                    file('WEBDL-1080p', 'GROUP', 1024),
                    file('WEBDL-720p', 'GROUP', 1024),
                ],
            },
            ['Sonarr imported 2 episodes', '2 files · WEBDL-1080p, WEBDL-720p · GROUP · 2.0 KB'],
        ],
        [
            'an album',
            {
                eventType: 'Download',
                instanceName: 'Lidarr',
                artist: { name: 'Paper Boats' },
                album: { title: 'Low Tide' },
                trackFiles: [file('FLAC', '', 2048)],
            },
            ['Paper Boats – Low Tide', 'Lidarr imported the album', 'FLAC · 2.0 KB'],
        ],
        ['a new movie', { eventType: 'MovieAdded', movie }, ['Radarr added the movie']],
        ['a new show', { eventType: 'SeriesAdd', series }, ['Sonarr added the show']],
        [
            'a new artist',
            { eventType: 'ArtistAdd', artist: { name: 'Paper Boats' } },
            ['Paper Boats', 'Lidarr added the artist'],
        ],
    ])('names %s', (_what, data, texts) => {
        webhook(data);

        for (const text of texts) expect(screen.getByText(text)).toBeInTheDocument();
    });

    it('says why it was ignored', () => {
        const message = 'Webhook ignored: Radarr is turned off';
        webhook({ eventType: 'Download', movie }, { disabled: true, message });

        expect(screen.getByText(message)).toBeInTheDocument();
        expect(screen.getByText('Radarr imported the movie')).toBeInTheDocument();
    });
});

it.each(['webhook', 'poster_rename'])('says what a %s job did and what it left for later', type => {
    const data = {
        media: { title: 'Harbor: Dawn' },
        module: 'poster_renamerr',
        dry_run: true,
        notes: ['Import not seen on Plex Main, uploading again in 10 min'],
        warnings: ['New copy not found in Plex yet; trying again in 10 min'],
        report: [{ heading: 'Movies: 1 got a new poster', lines: ['Harbor: Dawn (2025)'] }],
    };
    const message = 'Webhook processed successfully: Harbor: Dawn';
    open({ type, result: { message, data } });

    const texts = [
        'Dry run: Poster Renamerr made no changes, this is what it would do',
        ...data.notes,
        ...data.warnings,
        data.report[0].heading,
        'Harbor: Dawn (2025)',
    ];
    for (const text of texts) expect(screen.getByText(text)).toBeInTheDocument();
    expect(screen.queryByText(message)).not.toBeInTheDocument();
});

describe('a job that is no webhook', () => {
    it.each([
        ['Harbor: Dawn (2025)', movie],
        ['Paper Boats – Low Tide', { title: 'Low Tide', parent_title: 'Paper Boats', year: 1991 }],
    ])('names the item that a later upload is for: %s', (title, item) => {
        open({ type: 'poster_rename', payload: { media_items: [item] } });

        expect(screen.getByText(title)).toBeInTheDocument();
    });

    it('says how far a running job is, and no trigger the API did not give', () => {
        open({ type: 'media_sync', status: 'running', progress: 45 });

        expect(screen.getByText('45% done')).toBeInTheDocument();
    });

    const sync = (instance_name, items_processed) => ({
        instance_name,
        items_processed,
        duration: 4,
    });

    it.each([
        ['media_sync', {}, { data: { synced: 3, attempted: 4 } }, ['Synced 3 of 4 *arr instances']],
        ['media_sync', {}, { message: 'Media sync finished', data: {} }, ['Media sync finished']],
        [
            'cache_refresh',
            {},
            {
                message: 'Cache refresh completed: 2/2 instances successful',
                data: {
                    results: {
                        arr: [sync('Radarr', 1484)],
                        plex: [sync('Plex Main', 1)],
                        mappings: {},
                    },
                },
            },
            [
                'Cache refresh completed: 2/2 instances successful',
                'Radarr: 1,484 items in 4s',
                'Plex Main: 1 item in 4s',
            ],
        ],
        [
            'plex_metadata_scan',
            {},
            {
                data: {
                    stats: {
                        bundle_count: 1698,
                        variant_count: 44145,
                        bloat_count: 2,
                        bloat_size: 2048,
                    },
                    transcoder: { count: 10868, size_bytes: 1024 ** 2 },
                    warnings: ['1 folder could not be read'],
                },
            },
            [
                'Read 44,145 images of 1,698 items',
                'Found 2 bloat images (2.0 KB)',
                "Plex's photo cache: 10,868 files (1.0 MB)",
                '1 folder could not be read',
            ],
        ],
        [
            'plex_metadata_scan',
            {},
            { data: { stats: { bundle_count: 0 }, warnings: ["Could not read Plex's database"] } },
            ['Read no Plex images', "Could not read Plex's database"],
        ],
        [
            'kometa_assets_scan',
            {},
            { data: { stats: { stale_count: 1, orphan_count: null } } },
            ['Found 1 stale duplicate', 'Orphaned assets were not checked'],
        ],
        [
            'labelarr_bulk_sync',
            { source_instance: 'Radarr', plex_instance: 'Plex Main', dry_run: true },
            { data: { total: 3, changed: 1 } },
            [
                'From Radarr to Plex server Plex Main',
                '3 items checked, 1 with label changes',
                'Dry run: no labels were changed',
            ],
        ],
    ])('says what a %s did', (type, payload, result, texts) => {
        open({ type, payload, result });

        for (const text of texts) expect(screen.getByText(text)).toBeInTheDocument();
    });

    it('names the server a cache refresh could not read, and counts nothing for it', () => {
        const error_message = 'Connection failed: could not connect — see the server log';
        const results = {
            arr: [sync('Radarr', 1484), { ...sync('Sonarr', 0), success: false, error_message }],
            plex: [{ ...sync('Main', 12), error_message: 'could not read all of Films' }],
        };
        open({ type: 'cache_refresh', result: { data: { results } } });

        expect(screen.getByText('Radarr: 1,484 items in 4s')).toBeInTheDocument();
        expect(screen.getByText(`Sonarr (*arr instances): ${error_message}`)).toBeInTheDocument();
        expect(screen.queryByText(/^Sonarr: /)).not.toBeInTheDocument();
        expect(screen.getByText('Main: 12 items in 4s')).toBeInTheDocument();
        expect(screen.getByText(/^Main \(.+\): could not read all of Films$/)).toBeInTheDocument();
    });

    it('names a module and shows its message', () => {
        const message = 'Module queue_cleanarr was cancelled';
        open({
            type: 'module_run',
            module_name: 'queue_cleanarr',
            trigger: 'tagarr',
            result: { message },
        });

        expect(screen.getByText('Queue Cleanarr')).toBeInTheDocument();
        expect(screen.getByText('Tagarr')).toBeInTheDocument();
        expect(screen.getByText(message)).toBeInTheDocument();
    });

    it('shows the message of a job whose figures are stored in another shape', () => {
        const result = {
            message: 'Plex metadata scan complete',
            data: { stats: { bundle_count: 5 } },
        };
        open({ type: 'plex_metadata_scan', result });

        expect(screen.getByText('Plex metadata scan complete')).toBeInTheDocument();
    });

    it('says when a queued retry starts', () => {
        const scheduled_at = '2026-12-26T10:10:00';
        open({ type: 'poster_rename', status: 'pending', scheduled_at });

        expect(screen.getByText(/Starts after \d\d\/12\/2026/)).toBeInTheDocument();
    });

    it('shows no error of an earlier try once the job succeeded', () => {
        open({ type: 'media_sync', error: 'db busy', attempts: 2, max_attempts: 3 });

        expect(screen.queryByText('db busy')).not.toBeInTheDocument();
        expect(screen.getByText(/Attempt 2 of 3/)).toBeInTheDocument();
    });

    it('says which attempt failed', () => {
        open({
            type: 'media_sync',
            status: 'error',
            error: 'db busy',
            attempts: 3,
            max_attempts: 3,
        });

        expect(screen.getByText('db busy')).toBeInTheDocument();
        expect(screen.getByText(/Attempt 3 of 3/)).toBeInTheDocument();
    });
});

describe('a module run', () => {
    const DONE = 'Module tagarr completed successfully';
    const run = (data, job) =>
        open({
            type: 'module_run',
            module_name: 'tagarr',
            result: { message: DONE, data },
            ...job,
        });

    it('says what it did, what it left out and what went wrong', () => {
        run({
            module: 'tagarr',
            dry_run: true,
            notes: ['radarr-uhd: disabled; skipping.'],
            warnings: ['Radarr: connection failed.'],
            report: [{ heading: '1 movie tagged fel', lines: ['Harbor: Dawn (2025)'] }],
        });

        const texts = [
            'Dry run: Tagarr made no changes, this is what it would do',
            'radarr-uhd: disabled; skipping.',
            'Radarr: connection failed.',
            '1 movie tagged fel',
            'Harbor: Dawn (2025)',
        ];
        for (const text of texts) expect(screen.getByText(text)).toBeInTheDocument();
        expect(screen.queryByText(DONE)).not.toBeInTheDocument();
    });

    it('lists an item twice when the run did it on two servers', () => {
        const show = 'Long Winter (2016): 1 file';
        run({ report: [{ heading: 'Renamed: 2', lines: [show, show] }] });

        const text = screen.getByText('Renamed: 2').nextSibling;
        expect(text.textContent).toBe(`${show}\n${show}`);
    });

    it('shows a text without a heading, and the same one of two servers twice', () => {
        const report = { heading: '', lines: ['3 borders replaced'] };
        run({ report: [report, report] });

        expect(screen.getAllByText('3 borders replaced')).toHaveLength(2);
    });

    it('shows what a failed run did before its error', () => {
        const report = [{ heading: '', lines: ['Bloat images: 1 file moved'] }];
        run(undefined, { status: 'error', error: 'Job failed', result: { data: { report } } });

        expect(screen.getByText('Job failed')).toBeInTheDocument();
        expect(screen.getByText('Bloat images: 1 file moved')).toBeInTheDocument();
    });

    it('says that it was cancelled, also when it told what it did', () => {
        const message = 'Module tagarr was cancelled';
        const data = { cancelled: true, report: [{ heading: 'Renamed: 1', lines: ['Low Tide'] }] };
        run(data, { result: { message, data } });

        expect(screen.getByText(message)).toBeInTheDocument();
        expect(screen.getByText('Low Tide')).toBeInTheDocument();
    });

    it('does not say that a run completed when all it has is a warning', () => {
        run({ warnings: ['Radarr: connection failed.'] });

        expect(screen.queryByText(DONE)).not.toBeInTheDocument();
    });

    it('shows the message of a run that an older version stored', () => {
        run({ module: 'tagarr', duration: 4 });

        expect(screen.getByText(DONE)).toBeInTheDocument();
    });
});

it('keeps the stored job as raw data that can be copied', async () => {
    const writeText = vi.fn().mockResolvedValue();
    vi.stubGlobal('isSecureContext', true);
    vi.stubGlobal('navigator', { clipboard: { writeText } });
    open({ type: 'webhook', payload: { webhook_data: { movie } }, result: null });

    fireEvent.click(screen.getByText('Raw data'));
    fireEvent.click(screen.getByRole('button', { name: /Copy/ }));

    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Raw data copied'));
    expect(JSON.parse(writeText.mock.calls[0][0]).payload.webhook_data.movie).toEqual(movie);
    vi.unstubAllGlobals();
});
