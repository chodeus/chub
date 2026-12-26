import { act, render as rtlRender, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { UIStateProvider } from '../../contexts/UIStateContext.jsx';

const render = ui => rtlRender(ui, { wrapper: UIStateProvider });

// Mirrors every postersAPI method the page touches — a missing one surfaces as
// "x is not a function" from deep inside a render.
const mockPostersAPI = {
    listPlexMetadataByMedia: vi.fn(),
    enqueuePlexMetadataScan: vi.fn(),
    deletePlexMetadataVariant: vi.fn(),
    setPlexMetadataActive: vi.fn(),
    runPlexMetadataCleanup: vi.fn(),
    getPlexVariantUrl: vi.fn(() => ''),
    scanKometaAssets: vi.fn(),
    enqueueKometaAssetsScan: vi.fn(),
    deleteKometaOrphan: vi.fn(),
};
vi.mock('../../utils/api/posters.js', () => ({ postersAPI: mockPostersAPI }));
const mockJobsAPI = { tailJobLog: vi.fn(), getJob: vi.fn() };
vi.mock('../../utils/api/jobs.js', () => ({ jobsAPI: mockJobsAPI }));
vi.mock('../../hooks/useStreamToken.js', () => ({ useStreamToken: () => null }));
vi.mock('react-router', () => ({
    Link: ({ children, ...rest }) => <a {...rest}>{children}</a>,
}));
const toast = { success: vi.fn(), error: vi.fn(), warning: vi.fn() };
vi.mock('../../contexts/ToastContext.jsx', () => ({ useToast: () => toast }));

let scanPayload = null;
let scanError = null;
const refresh = vi.fn();
vi.mock('../../hooks/useApiData.js', () => ({
    useApiData: () => ({
        data: { data: scanPayload },
        isLoading: false,
        error: scanError,
        refresh,
    }),
}));

const PosterCleanarrPage = (await import('./PosterCleanarrPage.jsx')).default;

const variant = (path, filename, active = false) => ({
    path,
    filename,
    size: 1024,
    mtime: 0,
    kind: 'poster',
    source: 'uploads',
    active,
});

/** Two unanchored orphan bundles. The backend deliberately keeps these with
 *  rating_key null and title "" (plex_metadata.py) — the shape that used to
 *  collapse onto one identity in the tree Map and the detail lookup. Note the
 *  left-pane LIST was always keyed by bundle_path, so row count never regressed;
 *  the selection and stale-attribution tests are what cover that bug. */
const GHOST_A = {
    bundle_path: '/plex/Metadata/Movies/a/ghost_a.bundle',
    rating_key: null,
    title: '',
    year: null,
    metadata_type: null,
    metadata_type_label: null,
    library_section_id: null,
    library_name: null,
    variants: [variant('/plex/.../ghost_a/only_a', 'only_a')],
};
const GHOST_B = {
    bundle_path: '/plex/Metadata/Movies/b/ghost_b.bundle',
    rating_key: null,
    title: '',
    year: null,
    metadata_type: null,
    metadata_type_label: null,
    library_section_id: null,
    library_name: null,
    variants: [variant('/plex/.../ghost_b/only_b', 'only_b')],
};

const payload = bundles => ({
    bundles,
    stats: {
        bundle_count: bundles.length,
        variant_count: bundles.reduce((n, b) => n + b.variants.length, 0),
        bloat_count: 1,
        bloat_size: 1024,
        scanned_at: 0,
    },
    transcoder: null,
});

beforeEach(() => {
    scanPayload = null;
    scanError = null;
    localStorage.clear();
    // Must be set here, not at the mock literal: `mockReset` wipes a
    // module-scope mockResolvedValue before every test. A bare vi.fn() returns
    // undefined, which leaves staleItems empty and the stale-attribution memo
    // permanently short-circuited at its `if (!staleItems.length)` early exit.
    mockPostersAPI.scanKometaAssets.mockResolvedValue({ data: { stale: [], orphans: [] } });
    // Every job (cleanup or scan) reports done on its first poll.
    mockJobsAPI.tailJobLog.mockResolvedValue({
        data: { status: 'success', lines: '', next_offset: 0 },
    });
    mockJobsAPI.getJob.mockResolvedValue({ data: { job: { result: null } } });
});

/** getJob's answer for a cleanup that kept these run counts. */
const jobWith = counts => ({
    data: { job: { result: JSON.stringify({ data: { result: counts } }) } },
});

describe('Poster Cleanarr — unanchored bundle identity', () => {
    it('lists both null-rating_key bundles as separate rows', async () => {
        scanPayload = payload([GHOST_A, GHOST_B]);
        render(<PosterCleanarrPage />);
        // findAll, not getAll: the mount effect resolves asynchronously, and a
        // synchronous assertion races it into an act() warning.
        // Both render as "(unknown)" — title is "" for unanchored bundles.
        expect(await screen.findAllByText('(unknown)')).toHaveLength(2);
    });

    it('selecting one shows only that bundle’s variants, not the other’s', async () => {
        const user = userEvent.setup();
        scanPayload = payload([GHOST_A, GHOST_B]);
        render(<PosterCleanarrPage />);

        // Keyed by rating_key, the tree Map (last writer wins) and the detail
        // lookup (first match wins) resolved to DIFFERENT bundles, so clicking
        // the first row showed the second's files — and deleting removed them.
        // Variant tiles carry the filename as the image's alt text.
        await user.click(screen.getAllByText('(unknown)')[0]);
        expect(await screen.findByAltText('only_a')).toBeInTheDocument();
        expect(screen.queryByAltText('only_b')).not.toBeInTheDocument();

        await user.click(screen.getAllByText('(unknown)')[1]);
        expect(await screen.findByAltText('only_b')).toBeInTheDocument();
        expect(screen.queryByAltText('only_a')).not.toBeInTheDocument();
    });

    it('disables "Make active & delete rest" when the bundle has no Plex item', async () => {
        const user = userEvent.setup();
        scanPayload = payload([GHOST_A]);
        render(<PosterCleanarrPage />);

        await user.click(screen.getAllByText('(unknown)')[0]);
        await screen.findByAltText('only_a');
        // Ticking one variant is load-bearing: `disabled` is
        // `selectedPaths.size !== 1 || !detail.bundle.rating_key`, so without a
        // selection the size clause alone passes and the guard goes untested.
        await user.click(screen.getByRole('button', { name: 'Select variant' }));

        // rating_key null = nothing in Plex to promote against; the endpoint
        // 400s, so the control must not be offered.
        expect(screen.getByRole('button', { name: /Make active & delete rest/i })).toBeDisabled();
    });

    it('enables it once the bundle is anchored in Plex', async () => {
        const user = userEvent.setup();
        // The positive control — without it a blanket `disabled` would pass above.
        scanPayload = payload([{ ...GHOST_A, rating_key: 4242, title: 'Real Movie' }]);
        render(<PosterCleanarrPage />);

        await user.click(screen.getByText('Real Movie'));
        await screen.findByAltText('only_a');
        await user.click(screen.getByRole('button', { name: 'Select variant' }));

        expect(screen.getByRole('button', { name: /Make active & delete rest/i })).toBeEnabled();
    });
});

describe('Poster Cleanarr — stale folder attribution', () => {
    it('attributes a stale folder to the bundle it belongs to, keyed by bundle_path', async () => {
        const ANCHORED = {
            ...GHOST_A,
            bundle_path: '/plex/Metadata/Movies/r/real.bundle',
            rating_key: 4242,
            title: 'Real Movie',
            year: 2019,
            variants: [variant('/plex/.../real/only_real', 'only_real')],
        };
        // The counts map is read as staleByBundle.get(bundle.bundle_path); keying
        // it by rating_key again makes every badge read 0.
        mockPostersAPI.scanKometaAssets.mockResolvedValue({
            data: {
                stale: [
                    {
                        rating_key: 4242,
                        plex_title: 'Real Movie',
                        plex_year: 2019,
                        name: 'Real Movie (2019) [tmdb-1]',
                        canonical: 'Real Movie (2019)',
                        canonical_present: true,
                        size: 10,
                        folder: '/assets/Real Movie (2019) [tmdb-1]',
                    },
                ],
                orphans: [],
            },
        });
        scanPayload = payload([ANCHORED, GHOST_A]);
        render(<PosterCleanarrPage />);

        // The pill renders "⧉ 1" only on the row that owns the stale folder.
        expect(await screen.findByTitle('Stale duplicate asset')).toHaveTextContent('1');
    });

    it('does not attribute an unmatchable stale folder to an arbitrary unanchored bundle', async () => {
        // Both ghosts share rating_key null and title "" — indexing them would
        // let this land on whichever was seen last.
        mockPostersAPI.scanKometaAssets.mockResolvedValue({
            data: {
                stale: [
                    {
                        rating_key: null,
                        plex_title: '',
                        plex_year: null,
                        name: 'Nowhere (1999)',
                        canonical: 'Nowhere (1999)',
                        canonical_present: false,
                        size: 10,
                        folder: '/assets/Nowhere (1999)',
                    },
                ],
                orphans: [],
            },
        });
        scanPayload = payload([GHOST_A, GHOST_B]);
        render(<PosterCleanarrPage />);

        await screen.findAllByText('(unknown)');
        expect(screen.queryByTitle('Stale duplicate asset')).not.toBeInTheDocument();
    });

    it.each(['Real Movie (2019) {tmdb-1} [x]', 'Real Movie (2019) {tmdb-1} Remastered'])(
        'attributes a stale flat file with no Plex match by its current folder name (%s)',
        async canonicalFolder => {
            const ANCHORED = {
                ...GHOST_A,
                bundle_path: '/plex/Metadata/Movies/r/real.bundle',
                rating_key: 4242,
                title: 'Real Movie',
                year: 2019,
                variants: [variant('/plex/.../real/only_real', 'only_real')],
            };
            mockPostersAPI.scanKometaAssets.mockResolvedValue({
                data: {
                    stale: [
                        {
                            rating_key: null,
                            plex_title: '',
                            plex_year: null,
                            name: 'Real Film (2019) {tmdb-1}_logo.png',
                            canonical: 'Real Movie (2019) {tmdb-1}_logo.png',
                            canonical_folder: canonicalFolder,
                            canonical_present: true,
                            size: 10,
                            folder: '/assets/Real Film (2019) {tmdb-1}_logo.png',
                        },
                    ],
                    orphans: [],
                },
            });
            scanPayload = payload([ANCHORED, GHOST_A]);
            render(<PosterCleanarrPage />);

            const row = (await screen.findByText('Real Movie (2019)')).closest('.flex-1');
            expect(await within(row).findByTitle('Stale duplicate asset')).toHaveTextContent('1');
            expect(screen.getAllByTitle('Stale duplicate asset')).toHaveLength(1);
        }
    );
});

describe('Poster Cleanarr — persisted tree state', () => {
    it('ignores a stale v2 selection instead of stranding the page', async () => {
        // v2 stored { kind, ratingKey }; the tree is keyed by bundle_path now.
        localStorage.setItem(
            'chub_cleanarr_state_v2',
            JSON.stringify({ tab: 'all', selected: { kind: 'show', ratingKey: 123 } })
        );
        scanPayload = payload([GHOST_A]);
        render(<PosterCleanarrPage />);

        // The v3 key means the old blob is never read, so nothing is selected
        // and the left pane still lists the bundle.
        expect(await screen.findAllByText('(unknown)')).toHaveLength(1);
        expect(screen.getByText(/Select an item on the left/i)).toBeInTheDocument();
    });

    it('does not strand the mobile layout when a v2 selection is present', async () => {
        // Desktop can't see this: the left pane renders regardless. On mobile a
        // truthy `selected` HIDES the list, and "Back to list" lives inside the
        // detail pane — which never renders when the selection resolves to no
        // bundle. Reverting STATE_KEY to v2 leaves the page with no way out.
        const realMatchMedia = window.matchMedia;
        window.matchMedia = query => ({
            matches: query.includes('max-width: 767px'),
            media: query,
            addEventListener() {},
            removeEventListener() {},
        });
        try {
            localStorage.setItem(
                'chub_cleanarr_state_v2',
                JSON.stringify({ tab: 'all', selected: { kind: 'show', ratingKey: 123 } })
            );
            scanPayload = payload([GHOST_A]);
            render(<PosterCleanarrPage />);

            // The bundle list must still be reachable.
            expect(await screen.findAllByText('(unknown)')).toHaveLength(1);
        } finally {
            window.matchMedia = realMatchMedia;
        }
    });

    it('climbs from an episode to its season, then its show, by the breadcrumb', async () => {
        const user = userEvent.setup();
        const root = '/plex/Metadata/TV Shows/s/show.bundle/Uploads';
        const SHOW = {
            ...GHOST_A,
            bundle_path: '/plex/Metadata/TV Shows/s/show.bundle',
            rating_key: 77,
            title: 'My Show',
            metadata_type_label: 'show',
            variants: [
                variant(`${root}/posters/show_p`, 'show_p'),
                variant(`${root}/posters/seasons/1/s1_p`, 's1_p'),
                variant(`${root}/thumbs/seasons/1/episodes/2/e2_t`, 'e2_t'),
            ],
        };
        localStorage.setItem(
            'chub_cleanarr_state_v3',
            JSON.stringify({
                tab: 'all',
                selected: { kind: 'episode', bundlePath: SHOW.bundle_path, season: 1, episode: 2 },
            })
        );
        scanPayload = payload([SHOW]);
        render(<PosterCleanarrPage />);
        const header = (await screen.findByRole('heading', { name: 'Episode 2' })).closest(
            'header'
        );
        expect(screen.getByAltText('e2_t')).toBeInTheDocument();

        expect(within(header).queryByRole('button', { name: 'Episode 2' })).not.toBeInTheDocument();
        within(header).getByRole('button', { name: 'Season 1' }).focus();
        await user.keyboard('{Enter}');
        const seasonHeader = (await screen.findByRole('heading', { name: 'Season 1' })).closest(
            'header'
        );
        expect(screen.getByAltText('s1_p')).toBeInTheDocument();
        expect(screen.queryByAltText('e2_t')).not.toBeInTheDocument();

        expect(
            within(seasonHeader).queryByRole('button', { name: 'Season 1' })
        ).not.toBeInTheDocument();
        await user.click(within(seasonHeader).getByRole('button', { name: 'My Show' }));
        expect(await screen.findByRole('heading', { name: 'My Show' })).toBeInTheDocument();
        expect(screen.getByAltText('show_p')).toBeInTheDocument();
        expect(screen.queryByAltText('s1_p')).not.toBeInTheDocument();
    });
});

describe('Poster Cleanarr — stale and orphan lists stay current', () => {
    const STALE = {
        rating_key: null,
        plex_title: '',
        plex_year: null,
        name: 'Gone Movie (2019) {tmdb-1}',
        canonical: 'Gone Movie (2019) {tmdb-2}',
        canonical_present: true,
        size: 10,
        folder: '/assets/Gone Movie (2019) {tmdb-1}',
    };
    const ORPHAN = { path: '/assets/Lost Movie (2017)/poster.jpg', parsed: 'x', size: 10 };
    const OTHER = { path: '/assets/Lost Show (2018)/poster.jpg', parsed: 'y', size: 10 };

    // First read = before the cleanup; every later read = the rescan after it.
    const scansReturn = (before, after) =>
        mockPostersAPI.scanKometaAssets
            .mockResolvedValueOnce({ data: before })
            .mockResolvedValue({ data: after });

    beforeEach(() => {
        mockPostersAPI.enqueueKometaAssetsScan.mockResolvedValue({ data: { job_id: 2 } });
        mockPostersAPI.runPlexMetadataCleanup.mockResolvedValue({ data: { job_id: 1 } });
        scanPayload = payload([GHOST_A]);
    });

    it('re-reads the stale list once a Remove run with Stale ticked finishes', async () => {
        const user = userEvent.setup();
        scansReturn({ stale: [STALE], orphans: [] }, { stale: [], orphans: [] });
        render(<PosterCleanarrPage />);
        expect(await screen.findByText(/1 stale duplicate/)).toBeInTheDocument();

        await user.selectOptions(screen.getByRole('combobox'), 'remove');
        await user.click(screen.getByRole('button', { name: 'Stale' }));
        await user.click(screen.getByRole('button', { name: 'Delete bloat permanently' }));
        const confirm = await screen.findByRole('dialog');
        await user.click(within(confirm).getByRole('button', { name: 'Delete bloat permanently' }));

        // The job deleted the folders; the page used to keep showing them.
        await waitFor(() =>
            expect(screen.queryByText(/1 stale duplicate/)).not.toBeInTheDocument()
        );
        expect(mockPostersAPI.runPlexMetadataCleanup).toHaveBeenCalledWith(
            expect.objectContaining({
                stale_duplicates_enabled: true,
                stale_duplicates_mode: 'remove',
            })
        );
        expect(mockPostersAPI.enqueueKometaAssetsScan).toHaveBeenCalledTimes(1);
    });

    it('Run scan rescans the Kometa assets too', async () => {
        const user = userEvent.setup();
        mockPostersAPI.enqueuePlexMetadataScan.mockResolvedValue({ data: { job_id: 3 } });
        scansReturn({ stale: [STALE], orphans: [] }, { stale: [], orphans: [] });
        render(<PosterCleanarrPage />);
        expect(await screen.findByText(/1 stale duplicate/)).toBeInTheDocument();

        await user.click(screen.getByRole('button', { name: 'Run scan' }));

        await waitFor(() =>
            expect(screen.queryByText(/1 stale duplicate/)).not.toBeInTheDocument()
        );
        expect(mockPostersAPI.enqueueKometaAssetsScan).toHaveBeenCalledTimes(1);
    });

    it('a slower, older read never overwrites a newer one', async () => {
        const user = userEvent.setup();
        let finishMountRead;
        mockPostersAPI.enqueuePlexMetadataScan.mockResolvedValue({ data: { job_id: 3 } });
        mockPostersAPI.scanKometaAssets
            .mockReturnValueOnce(new Promise(resolve => (finishMountRead = resolve)))
            .mockResolvedValue({ data: { stale: [], orphans: [OTHER] } });
        render(<PosterCleanarrPage />);

        await user.click(await screen.findByRole('button', { name: 'Run scan' }));
        expect(await screen.findByText(OTHER.path)).toBeInTheDocument();
        await act(async () => finishMountRead({ data: { stale: [], orphans: [ORPHAN] } }));

        expect(screen.queryByText(ORPHAN.path)).not.toBeInTheDocument();
        expect(screen.getByText(OTHER.path)).toBeInTheDocument();
    });

    it('deletes one orphan and lists what the server says is left, without a rescan', async () => {
        const user = userEvent.setup();
        // The delete's re-check no longer finds this one either: the server's list must win.
        const GONE_TOO = { path: '/assets/Lost Film (2016)/poster.jpg', parsed: 'z', size: 10 };
        mockPostersAPI.scanKometaAssets.mockResolvedValue({
            data: { stale: [], orphans: [ORPHAN, OTHER, GONE_TOO] },
        });
        mockPostersAPI.deleteKometaOrphan.mockResolvedValue({
            data: { path: ORPHAN.path, orphans: [OTHER] },
        });
        render(<PosterCleanarrPage />);

        await user.click(await screen.findByRole('button', { name: `Delete ${ORPHAN.path}` }));
        expect(mockPostersAPI.deleteKometaOrphan).not.toHaveBeenCalled();
        await user.click(
            within(await screen.findByRole('dialog')).getByRole('button', { name: 'Delete' })
        );

        await waitFor(() => expect(screen.queryByText(ORPHAN.path)).not.toBeInTheDocument());
        expect(screen.queryByText(GONE_TOO.path)).not.toBeInTheDocument();
        expect(screen.getByText(OTHER.path)).toBeInTheDocument();
        expect(mockPostersAPI.deleteKometaOrphan).toHaveBeenCalledWith(ORPHAN.path);
        expect(mockPostersAPI.enqueueKometaAssetsScan).not.toHaveBeenCalled();
    });

    it('says why on a 409 and lists what the server sent back', async () => {
        const user = userEvent.setup();
        mockPostersAPI.scanKometaAssets.mockResolvedValue({
            data: { stale: [], orphans: [ORPHAN, OTHER] },
        });
        mockPostersAPI.deleteKometaOrphan.mockRejectedValue(
            Object.assign(new Error('Not an orphan'), {
                status: 409,
                data: { data: { orphans: [OTHER] } },
            })
        );
        render(<PosterCleanarrPage />);

        await user.click(await screen.findByRole('button', { name: `Delete ${ORPHAN.path}` }));
        await user.click(
            within(await screen.findByRole('dialog')).getByRole('button', { name: 'Delete' })
        );

        await waitFor(() => expect(screen.queryByText(ORPHAN.path)).not.toBeInTheDocument());
        expect(toast.error).toHaveBeenCalledWith(expect.stringMatching(/No longer an orphan/));
        expect(mockPostersAPI.enqueueKometaAssetsScan).not.toHaveBeenCalled();
    });

    it('rescans when a delete gets no answer back', async () => {
        const user = userEvent.setup();
        // The server finished the delete after the browser gave up waiting.
        scansReturn({ stale: [], orphans: [ORPHAN, OTHER] }, { stale: [], orphans: [OTHER] });
        mockPostersAPI.deleteKometaOrphan.mockRejectedValue(
            Object.assign(new Error('Request timeout'), { status: 408 })
        );
        render(<PosterCleanarrPage />);

        await user.click(await screen.findByRole('button', { name: `Delete ${ORPHAN.path}` }));
        await user.click(
            within(await screen.findByRole('dialog')).getByRole('button', { name: 'Delete' })
        );

        await waitFor(() => expect(screen.queryByText(ORPHAN.path)).not.toBeInTheDocument());
        expect(toast.error).toHaveBeenCalledWith('Failed to delete orphan');
        expect(mockPostersAPI.enqueueKometaAssetsScan).toHaveBeenCalledTimes(1);
    });

    it('keeps the list when the server could not check the orphan', async () => {
        const user = userEvent.setup();
        mockPostersAPI.scanKometaAssets.mockResolvedValue({
            data: { stale: [], orphans: [ORPHAN, OTHER] },
        });
        mockPostersAPI.deleteKometaOrphan.mockRejectedValue(
            Object.assign(new Error('Orphan check unavailable'), {
                status: 503,
                data: { success: false, error_code: 'ORPHAN_CHECK_UNAVAILABLE' },
            })
        );
        render(<PosterCleanarrPage />);

        await user.click(await screen.findByRole('button', { name: `Delete ${ORPHAN.path}` }));
        await user.click(
            within(await screen.findByRole('dialog')).getByRole('button', { name: 'Delete' })
        );

        await waitFor(() =>
            expect(toast.error).toHaveBeenCalledWith(expect.stringMatching(/unavailable/))
        );
        expect(screen.getByText(ORPHAN.path)).toBeInTheDocument();
        expect(screen.getByText(OTHER.path)).toBeInTheDocument();
        expect(mockPostersAPI.enqueueKometaAssetsScan).not.toHaveBeenCalled();
    });

    it('starts no rescan once the page has gone', async () => {
        const user = userEvent.setup();
        let failDelete;
        mockPostersAPI.scanKometaAssets.mockResolvedValue({
            data: { stale: [], orphans: [ORPHAN] },
        });
        mockPostersAPI.deleteKometaOrphan.mockReturnValue(
            new Promise((_, reject) => (failDelete = reject))
        );
        const { unmount } = render(<PosterCleanarrPage />);

        await user.click(await screen.findByRole('button', { name: `Delete ${ORPHAN.path}` }));
        await user.click(
            within(await screen.findByRole('dialog')).getByRole('button', { name: 'Delete' })
        );
        unmount();
        // No answer after leaving: the recovery rescan would queue a scan nobody reads.
        await act(async () =>
            failDelete(Object.assign(new Error('Request timeout'), { status: 408 }))
        );

        expect(mockPostersAPI.enqueueKometaAssetsScan).not.toHaveBeenCalled();
    });

    it('allows one row delete at a time', async () => {
        const user = userEvent.setup();
        let finishDelete;
        mockPostersAPI.scanKometaAssets.mockResolvedValue({
            data: { stale: [], orphans: [ORPHAN, OTHER] },
        });
        mockPostersAPI.deleteKometaOrphan.mockReturnValue(
            new Promise(resolve => (finishDelete = resolve))
        );
        render(<PosterCleanarrPage />);

        await user.click(await screen.findByRole('button', { name: `Delete ${ORPHAN.path}` }));
        await user.click(
            within(await screen.findByRole('dialog')).getByRole('button', { name: 'Delete' })
        );

        expect(screen.getByRole('button', { name: `Delete ${OTHER.path}` })).toBeDisabled();
        expect(screen.getByRole('button', { name: 'Delete all' })).toBeDisabled();
        await act(async () => finishDelete({ data: { orphans: [OTHER] } }));
        expect(screen.getByRole('button', { name: `Delete ${OTHER.path}` })).toBeEnabled();
    });

    it('a read that started before a delete never brings its row back', async () => {
        const user = userEvent.setup();
        let finishOldRead;
        mockPostersAPI.enqueuePlexMetadataScan.mockResolvedValue({ data: { job_id: 3 } });
        mockPostersAPI.scanKometaAssets
            .mockResolvedValueOnce({ data: { stale: [], orphans: [ORPHAN, OTHER] } })
            .mockReturnValueOnce(new Promise(resolve => (finishOldRead = resolve)))
            .mockResolvedValue({ data: { stale: [], orphans: [OTHER] } });
        mockPostersAPI.deleteKometaOrphan.mockResolvedValue({ data: { orphans: [OTHER] } });
        render(<PosterCleanarrPage />);

        // Run scan's read is held mid-flight while the row is deleted.
        await user.click(await screen.findByRole('button', { name: 'Run scan' }));
        await waitFor(() => expect(mockPostersAPI.scanKometaAssets).toHaveBeenCalledTimes(2));
        await user.click(screen.getByRole('button', { name: `Delete ${ORPHAN.path}` }));
        await user.click(
            within(await screen.findByRole('dialog')).getByRole('button', { name: 'Delete' })
        );
        await waitFor(() => expect(mockPostersAPI.scanKometaAssets).toHaveBeenCalledTimes(3));
        await act(async () => finishOldRead({ data: { stale: [], orphans: [ORPHAN, OTHER] } }));

        expect(screen.queryByText(ORPHAN.path)).not.toBeInTheDocument();
        expect(screen.getByText(OTHER.path)).toBeInTheDocument();
    });

    it('rescans again when a delete discarded the walk it waited for', async () => {
        const user = userEvent.setup();
        mockPostersAPI.enqueuePlexMetadataScan.mockResolvedValue({ data: { job_id: 3 } });
        mockPostersAPI.scanKometaAssets
            .mockResolvedValueOnce({ data: { stale: [STALE], orphans: [] } })
            .mockResolvedValueOnce({ data: { stale: [], orphans: [], scan_required: true } })
            .mockResolvedValue({ data: { stale: [], orphans: [OTHER] } });
        render(<PosterCleanarrPage />);
        expect(await screen.findByText(/1 stale duplicate/)).toBeInTheDocument();

        await user.click(screen.getByRole('button', { name: 'Run scan' }));

        expect(await screen.findByText(OTHER.path)).toBeInTheDocument();
        expect(mockPostersAPI.enqueueKometaAssetsScan).toHaveBeenCalledTimes(2);
    });

    it('a refresh that cannot start keeps the lists and says so', async () => {
        const user = userEvent.setup();
        mockPostersAPI.enqueuePlexMetadataScan.mockResolvedValue({ data: { job_id: 3 } });
        mockPostersAPI.scanKometaAssets.mockResolvedValue({
            data: { stale: [], orphans: [ORPHAN] },
        });
        mockPostersAPI.enqueueKometaAssetsScan.mockRejectedValue(new Error('offline'));
        render(<PosterCleanarrPage />);
        expect(await screen.findByText(ORPHAN.path)).toBeInTheDocument();

        await user.click(screen.getByRole('button', { name: 'Run scan' }));

        await waitFor(() =>
            expect(toast.error).toHaveBeenCalledWith('Could not refresh the stale and orphan lists')
        );
        expect(screen.getByText(ORPHAN.path)).toBeInTheDocument();
    });

    it('a rescan job that fails keeps the lists and says so', async () => {
        const user = userEvent.setup();
        mockPostersAPI.enqueuePlexMetadataScan.mockResolvedValue({ data: { job_id: 3 } });
        mockPostersAPI.scanKometaAssets.mockResolvedValue({
            data: { stale: [], orphans: [ORPHAN] },
        });
        mockJobsAPI.tailJobLog.mockResolvedValue({
            data: { status: 'error', lines: '', next_offset: 0 },
        });
        render(<PosterCleanarrPage />);
        expect(await screen.findByText(ORPHAN.path)).toBeInTheDocument();

        await user.click(screen.getByRole('button', { name: 'Run scan' }));

        await waitFor(() =>
            expect(toast.error).toHaveBeenCalledWith('Could not refresh the stale and orphan lists')
        );
        expect(screen.getByText(ORPHAN.path)).toBeInTheDocument();
    });

    it('warns that the lists skipped a folder the scan could not list', async () => {
        const why =
            'The orphan scan could not list 1 folder(s) inside the asset dirs, such as /assets/Locked (Permission denied); their assets were not checked.';
        mockPostersAPI.scanKometaAssets.mockResolvedValue({
            data: { stale: [], orphans: [ORPHAN], unlisted: [why] },
        });
        render(<PosterCleanarrPage />);

        expect(await screen.findByText(ORPHAN.path)).toBeInTheDocument();
        expect(toast.warning).toHaveBeenCalledWith(why);
    });

    it('a rescan that could not check the orphans keeps them and says why', async () => {
        const user = userEvent.setup();
        const why = 'Include Collections is on, but no Plex instance is selected';
        mockPostersAPI.enqueuePlexMetadataScan.mockResolvedValue({ data: { job_id: 3 } });
        mockPostersAPI.scanKometaAssets
            .mockResolvedValueOnce({ data: { stale: [], orphans: [ORPHAN] } })
            .mockResolvedValue({ data: { stale: [STALE], orphans: null, orphan_error: why } });
        render(<PosterCleanarrPage />);
        expect(await screen.findByText(ORPHAN.path)).toBeInTheDocument();

        await user.click(screen.getByRole('button', { name: 'Run scan' }));

        await waitFor(() => expect(toast.error).toHaveBeenCalledWith(why));
        expect(screen.getByText(ORPHAN.path)).toBeInTheDocument();
        expect(screen.getByText(/1 stale duplicate/)).toBeInTheDocument();
    });

    it('refreshes the lists even when the log is hidden before the job ends', async () => {
        const user = userEvent.setup();
        let jobDone = false;
        mockJobsAPI.tailJobLog.mockImplementation(jobId =>
            Promise.resolve({
                data: {
                    status: jobId === 1 && !jobDone ? 'running' : 'success',
                    lines: '',
                    next_offset: 0,
                },
            })
        );
        scansReturn({ stale: [], orphans: [ORPHAN] }, { stale: [], orphans: [] });
        render(<PosterCleanarrPage />);

        await user.click(await screen.findByRole('button', { name: 'Delete all' }));
        await user.click(
            within(await screen.findByRole('dialog')).getByRole('button', { name: 'Delete' })
        );
        await user.click(await screen.findByRole('button', { name: 'Hide (job keeps running)' }));
        jobDone = true;

        await waitFor(() => expect(screen.queryByText(ORPHAN.path)).not.toBeInTheDocument(), {
            timeout: 4000,
        });
    });

    it('starts no rescan when it loses track of the cleanup job', async () => {
        const user = userEvent.setup();
        const realNow = Date.now();
        let dateSpy = null;
        mockJobsAPI.tailJobLog.mockImplementation(() => {
            // After the first failed poll, jump past the one-minute give-up window
            if (!dateSpy) dateSpy = vi.spyOn(Date, 'now').mockReturnValue(realNow + 61_000);
            return Promise.reject(new Error('502'));
        });
        scansReturn({ stale: [], orphans: [ORPHAN] }, { stale: [], orphans: [] });
        render(<PosterCleanarrPage />);
        try {
            await user.click(await screen.findByRole('button', { name: 'Delete all' }));
            await user.click(
                within(await screen.findByRole('dialog')).getByRole('button', { name: 'Delete' })
            );
            await user.click(
                await screen.findByRole('button', { name: 'Hide (job keeps running)' })
            );
            await new Promise(r => setTimeout(r, 3500));

            expect(mockJobsAPI.tailJobLog.mock.calls.length).toBeGreaterThanOrEqual(2);
            expect(mockPostersAPI.enqueueKometaAssetsScan).not.toHaveBeenCalled();
        } finally {
            dateSpy?.mockRestore();
        }
    }, 8000);

    it('warns when Delete all collapses onto a run already in flight', async () => {
        const user = userEvent.setup();
        mockPostersAPI.scanKometaAssets.mockResolvedValue({
            data: { stale: [], orphans: [ORPHAN] },
        });
        mockPostersAPI.runPlexMetadataCleanup.mockResolvedValue({
            data: { job_id: 9, deduped: true },
        });
        render(<PosterCleanarrPage />);

        await user.click(await screen.findByRole('button', { name: 'Delete all' }));
        await user.click(
            within(await screen.findByRole('dialog')).getByRole('button', { name: 'Delete' })
        );

        await waitFor(() =>
            expect(toast.warning).toHaveBeenCalledWith(
                expect.stringMatching(/already running \(job #9\)/)
            )
        );
        // This request never started a run; the joined run's end is still reported.
        await waitFor(() =>
            expect(toast.success.mock.calls).toEqual([['Poster Cleanarr finished (job #9)']])
        );
    });

    it('Delete all runs only the orphan pass in remove mode, then rescans', async () => {
        const user = userEvent.setup();
        scansReturn({ stale: [], orphans: [ORPHAN] }, { stale: [], orphans: [] });
        render(<PosterCleanarrPage />);

        await user.click(await screen.findByRole('button', { name: 'Delete all' }));
        expect(mockPostersAPI.runPlexMetadataCleanup).not.toHaveBeenCalled();
        await user.click(
            within(await screen.findByRole('dialog')).getByRole('button', { name: 'Delete' })
        );

        await waitFor(() => expect(screen.queryByText(ORPHAN.path)).not.toBeInTheDocument());
        expect(mockPostersAPI.runPlexMetadataCleanup).toHaveBeenCalledWith({
            mode: 'nothing',
            orphan_assets_enabled: true,
            orphan_assets_mode: 'remove',
            stale_duplicates_enabled: false,
            overlays_only: false,
        });
    });
});

describe('Poster Cleanarr — variant delete re-check', () => {
    const anchored = { ...GHOST_A, rating_key: 4242, title: 'Real Movie' };

    const deleteTheSelectedVariant = async user => {
        render(<PosterCleanarrPage />);
        await user.click(screen.getByText('Real Movie'));
        await screen.findByAltText('only_a');
        await user.click(screen.getByRole('button', { name: 'Select variant' }));
        await user.click(screen.getByRole('button', { name: /Delete selected/i }));
        await user.click(screen.getByRole('button', { name: 'Delete 1' }));
    };

    it('keeps a variant Plex uses now, says so, and rescans', async () => {
        const user = userEvent.setup();
        scanPayload = payload([anchored]);
        mockPostersAPI.deletePlexMetadataVariant.mockRejectedValue({ status: 409, data: {} });

        await deleteTheSelectedVariant(user);

        await waitFor(() =>
            expect(toast.error).toHaveBeenCalledWith('Deleted 0, 1 in use by Plex')
        );
        expect(mockPostersAPI.enqueuePlexMetadataScan).toHaveBeenCalled();
    });

    it('keeps a single variant Plex uses now, says why, and rescans', async () => {
        const user = userEvent.setup();
        scanPayload = payload([anchored]);
        mockPostersAPI.deletePlexMetadataVariant.mockRejectedValue({ status: 409, data: {} });
        render(<PosterCleanarrPage />);
        await user.click(screen.getByText('Real Movie'));
        await user.click(await screen.findByAltText('only_a'));

        await user.click(screen.getByRole('button', { name: 'Delete this variant' }));

        await waitFor(() =>
            expect(toast.error).toHaveBeenCalledWith(
                'Plex is using this variant now — it was not deleted'
            )
        );
        expect(mockPostersAPI.enqueuePlexMetadataScan).toHaveBeenCalled();
    });

    it('counts other failures as failed without a rescan', async () => {
        const user = userEvent.setup();
        scanPayload = payload([anchored]);
        mockPostersAPI.deletePlexMetadataVariant.mockRejectedValue({ status: 503, data: {} });

        await deleteTheSelectedVariant(user);

        await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Deleted 0, 1 failed'));
        expect(mockPostersAPI.enqueuePlexMetadataScan).not.toHaveBeenCalled();
    });
});

describe('Poster Cleanarr — deletes off a local disk', () => {
    const anchored = { ...GHOST_A, rating_key: 4242, title: 'Real Movie' };
    const OFF = "Off: Plex's database is not on a local disk (the scan warning says how to fix it)";
    const WARNING = "Plex's database is on fuse.shfs, not a local disk: variant deletes are off";

    const openTheVariant = async (user, deletesOff) => {
        scanPayload = {
            ...payload([anchored]),
            warnings: deletesOff ? [WARNING] : [],
            deletes_off: deletesOff,
        };
        render(<PosterCleanarrPage />);
        await user.click(screen.getByText('Real Movie'));
        await screen.findByAltText('only_a');
        await user.click(screen.getByRole('button', { name: 'Select variant' }));
    };

    it('greys out every variant delete, says why, and keeps Make active in Plex', async () => {
        const user = userEvent.setup();
        await openTheVariant(user, true);

        expect(screen.getByText(WARNING)).toBeInTheDocument();
        for (const name of [/Delete selected/i, /Make active & delete rest/i]) {
            const button = screen.getByRole('button', { name });
            expect(button).toBeDisabled();
            expect(button).toHaveAttribute('title', OFF);
        }
        await user.click(screen.getByAltText('only_a'));
        const single = screen.getByRole('button', { name: 'Delete this variant' });
        expect(single).toBeDisabled();
        expect(single).toHaveAttribute('title', OFF);
        expect(screen.getByRole('button', { name: 'Make active in Plex' })).toBeEnabled();
    });

    it('leaves them on for a database on a local disk', async () => {
        const user = userEvent.setup();
        await openTheVariant(user, false);

        expect(screen.getByRole('button', { name: /Delete selected/i })).toBeEnabled();
        expect(screen.getByRole('button', { name: /Make active & delete rest/i })).toBeEnabled();
        await user.click(screen.getByAltText('only_a'));
        expect(screen.getByRole('button', { name: 'Delete this variant' })).toBeEnabled();
    });
});

describe('Poster Cleanarr — each mode runs what it says', () => {
    beforeEach(() => {
        mockPostersAPI.runPlexMetadataCleanup.mockResolvedValue({ data: { job_id: 1 } });
        scanPayload = payload([GHOST_A]);
    });

    const PASSES = ['Bloat', 'Stale', 'Orphan', 'Overlays only'];
    const pass = name => screen.getByRole('button', { name });
    const tick = (user, name) => user.click(pass(name));
    const chooseMode = (user, mode) => user.selectOptions(screen.getByRole('combobox'), mode);

    it.each([
        ['restore', 'Restore files'],
        ['clear', 'Clear restore dir'],
    ])('%s acts on the restore directory alone, whatever is ticked', async (mode, action) => {
        const user = userEvent.setup();
        render(<PosterCleanarrPage />);
        await chooseMode(user, 'move');
        for (const name of ['Bloat', 'Stale', 'Orphan']) await tick(user, name);
        await chooseMode(user, mode);

        expect(PASSES.map(name => pass(name).disabled)).toEqual([true, true, true, true]);
        await user.click(screen.getByRole('button', { name: action }));
        if (mode === 'clear') {
            const confirm = await screen.findByRole('dialog');
            await user.click(within(confirm).getByRole('button', { name: action }));
        }
        await waitFor(() => expect(mockPostersAPI.runPlexMetadataCleanup).toHaveBeenCalled());
        expect(mockPostersAPI.runPlexMetadataCleanup.mock.calls).toEqual([[{ mode }]]);
        await waitFor(() => expect(mockJobsAPI.tailJobLog).toHaveBeenCalled());
        await new Promise(r => setTimeout(r, 100));
        expect(mockPostersAPI.enqueueKometaAssetsScan).not.toHaveBeenCalled();
    });

    it.each([
        ['restore', 'Restore files'],
        ['clear', 'Clear restore dir'],
    ])('%s shows no pass ticked and runs before any scan', async (mode, action) => {
        const user = userEvent.setup();
        scanPayload = null;
        render(<PosterCleanarrPage />);
        await chooseMode(user, mode);

        expect(PASSES.map(name => pass(name).textContent)).toEqual(PASSES);
        await user.click(screen.getByRole('button', { name: action }));
        if (mode === 'clear') {
            const confirm = await screen.findByRole('dialog');
            await user.click(within(confirm).getByRole('button', { name: action }));
        }
        await waitFor(() =>
            expect(mockPostersAPI.runPlexMetadataCleanup.mock.calls).toEqual([[{ mode }]])
        );
    });

    it.each([
        ['error', 'error', 'Move failed (job #1): see the Jobs page'],
        ['cancelled', 'warning', 'Move was cancelled (job #1)'],
    ])('a Move that ends %s says so and shows what a rescan finds', async (status, level, text) => {
        const user = userEvent.setup();
        const stuck = variant('/plex/.../ghost_a/stuck_a', 'stuck_a');
        scanPayload = payload([{ ...GHOST_A, variants: [...GHOST_A.variants, stuck] }]);
        mockJobsAPI.tailJobLog.mockResolvedValue({ data: { status, lines: '', next_offset: 0 } });
        mockPostersAPI.enqueuePlexMetadataScan.mockResolvedValue({ data: { job_id: 3 } });
        render(<PosterCleanarrPage />);
        await user.click(await screen.findByText('(unknown)'));
        expect(await screen.findByAltText('only_a')).toBeInTheDocument();
        expect(screen.getByAltText('stuck_a')).toBeInTheDocument();
        await user.click(await screen.findByRole('button', { name: 'Select all bloat' }));
        await chooseMode(user, 'move');
        // On disk after the run: only_a went, stuck_a stayed.
        refresh.mockImplementation(async () => {
            scanPayload = payload([{ ...GHOST_A, variants: [stuck] }]);
            return true;
        });
        await user.click(screen.getByRole('button', { name: 'Move bloat to restore' }));

        await waitFor(() => expect(toast[level]).toHaveBeenCalledWith(text));
        await waitFor(() => expect(screen.queryByAltText('only_a')).not.toBeInTheDocument());
        expect(screen.getByAltText('stuck_a')).toBeInTheDocument();
        expect(mockPostersAPI.enqueuePlexMetadataScan).toHaveBeenCalledTimes(1);
    });

    it('a whole-library Remove says what it removed and skipped, then rescans', async () => {
        const user = userEvent.setup();
        mockPostersAPI.enqueuePlexMetadataScan.mockResolvedValue({ data: { job_id: 3 } });
        mockJobsAPI.getJob.mockResolvedValue(
            jobWith({
                mode: 'remove',
                bloat: { count: 10, size_human: '3.3 MB', ignored_non_overlay: 2073 },
                stale: { count: 0, size_human: '0.0 B', mode: '' },
                orphan: { count: 0, size_human: '0.0 B', mode: '' },
            })
        );
        render(<PosterCleanarrPage />);
        await chooseMode(user, 'remove');
        await tick(user, 'Overlays only');
        await user.click(screen.getByRole('button', { name: 'Delete bloat permanently' }));
        const confirm = await screen.findByRole('dialog');
        await user.click(within(confirm).getByRole('button', { name: 'Delete bloat permanently' }));

        await waitFor(() =>
            expect(toast.success).toHaveBeenCalledWith(
                'Removed 10 bloat images (3.3 MB). Skipped 2,073 bloat images without the Kometa overlay tag (Overlays only is on).'
            )
        );
        expect(mockJobsAPI.getJob).toHaveBeenCalledWith(1, { useCache: false });
        await waitFor(() =>
            expect(mockPostersAPI.enqueuePlexMetadataScan).toHaveBeenCalledTimes(1)
        );
    });

    it('a finished run whose counts cannot be read still says it finished', async () => {
        const user = userEvent.setup();
        mockJobsAPI.getJob.mockRejectedValue(new Error('offline'));
        render(<PosterCleanarrPage />);
        await chooseMode(user, 'restore');
        await user.click(screen.getByRole('button', { name: 'Restore files' }));

        await waitFor(() =>
            expect(toast.success).toHaveBeenCalledWith('Restore finished (job #1)')
        );
    });

    it('selected variants an Overlays only Move may skip stay until a rescan', async () => {
        const user = userEvent.setup();
        mockPostersAPI.enqueuePlexMetadataScan.mockResolvedValue({ data: { job_id: 3 } });
        render(<PosterCleanarrPage />);
        await user.click(await screen.findByText('(unknown)'));
        expect(await screen.findByAltText('only_a')).toBeInTheDocument();
        await user.click(await screen.findByRole('button', { name: 'Select all bloat' }));
        await chooseMode(user, 'move');
        await tick(user, 'Overlays only');
        // On disk after the run: only_a had no overlay tag, so it stayed.
        refresh.mockResolvedValue(true);
        await user.click(screen.getByRole('button', { name: 'Move bloat to restore' }));

        await waitFor(() =>
            expect(mockPostersAPI.enqueuePlexMetadataScan).toHaveBeenCalledTimes(1)
        );
        await waitFor(() => expect(refresh).toHaveBeenCalled());
        expect(screen.getByAltText('only_a')).toBeInTheDocument();
    });

    it.each([
        ['move', 'Move bloat to restore'],
        ['remove', 'Delete bloat permanently'],
    ])('%s cannot run before any Plex scan', async (mode, action) => {
        const user = userEvent.setup();
        scanPayload = null;
        render(<PosterCleanarrPage />);
        await chooseMode(user, mode);

        expect(pass('Bloat')).toHaveAttribute('aria-pressed', 'true');
        expect(screen.getByRole('button', { name: action })).toBeDisabled();
    });

    it('after a Restore a fresh scan sets the tiles: a deleted variant stays gone', async () => {
        const user = userEvent.setup();
        const gone = variant('/plex/.../ghost_a/gone_b', 'gone_b');
        scanPayload = payload([{ ...GHOST_A, variants: [...GHOST_A.variants, gone] }]);
        render(<PosterCleanarrPage />);
        await user.click(await screen.findByText('(unknown)'));
        await user.click(await screen.findByAltText('gone_b'));
        await user.click(screen.getByRole('button', { name: 'Delete this variant' }));
        await waitFor(() => expect(screen.queryByAltText('gone_b')).not.toBeInTheDocument());
        await user.click(await screen.findByRole('button', { name: 'Select variant' }));
        await chooseMode(user, 'move');
        await user.click(screen.getByRole('button', { name: 'Move bloat to restore' }));
        await waitFor(() => expect(screen.queryByAltText('only_a')).not.toBeInTheDocument());

        // On disk after the Restore: the moved variant is back, the deleted one is not.
        let finishScan;
        mockPostersAPI.enqueuePlexMetadataScan.mockReturnValue(
            new Promise(r => (finishScan = () => r({ data: { job_id: 3 } })))
        );
        refresh.mockImplementation(async () => {
            scanPayload = payload([GHOST_A]);
            return true;
        });
        const readsBefore = refresh.mock.calls.length;
        await chooseMode(user, 'restore');
        await user.click(screen.getByRole('button', { name: 'Restore files' }));
        await waitFor(() => expect(mockPostersAPI.enqueuePlexMetadataScan).toHaveBeenCalled());
        expect(screen.queryByAltText('gone_b')).not.toBeInTheDocument();
        expect(screen.queryByAltText('only_a')).not.toBeInTheDocument();

        finishScan();
        expect(await screen.findByAltText('only_a')).toBeInTheDocument();
        expect(screen.queryByAltText('gone_b')).not.toBeInTheDocument();
        expect(refresh.mock.calls.length - readsBefore).toBe(1);
        expect(mockPostersAPI.enqueuePlexMetadataScan).toHaveBeenCalledTimes(1);
    });

    it('a rescan whose read fails keeps deleted variants hidden', async () => {
        const user = userEvent.setup();
        const gone = variant('/plex/.../ghost_a/gone_b', 'gone_b');
        scanPayload = payload([{ ...GHOST_A, variants: [...GHOST_A.variants, gone] }]);
        mockPostersAPI.enqueuePlexMetadataScan.mockResolvedValue({ data: { job_id: 3 } });
        refresh.mockResolvedValue(false);
        render(<PosterCleanarrPage />);
        await user.click(await screen.findByText('(unknown)'));
        await user.click(await screen.findByAltText('gone_b'));
        await user.click(screen.getByRole('button', { name: 'Delete this variant' }));
        await waitFor(() => expect(screen.queryByAltText('gone_b')).not.toBeInTheDocument());

        const readsBefore = refresh.mock.calls.length;
        await user.click(screen.getByRole('button', { name: 'Run scan' }));
        await waitFor(() => expect(refresh.mock.calls.length - readsBefore).toBe(1));
        await act(async () => {});
        expect(screen.queryByAltText('gone_b')).not.toBeInTheDocument();
        expect(screen.getByAltText('only_a')).toBeInTheDocument();
    });

    it('a Restore rescans when a scan lands while it runs', async () => {
        const user = userEvent.setup();
        scanPayload = null;
        let finishRestore;
        const restoring = new Promise(
            r =>
                (finishRestore = () =>
                    r({ data: { status: 'success', lines: '', next_offset: 0 } }))
        );
        mockJobsAPI.tailJobLog.mockImplementation(id =>
            id === 1
                ? restoring
                : Promise.resolve({ data: { status: 'success', lines: '', next_offset: 0 } })
        );
        mockPostersAPI.enqueuePlexMetadataScan.mockResolvedValue({ data: { job_id: 3 } });
        render(<PosterCleanarrPage />);
        await chooseMode(user, 'restore');
        await user.click(screen.getByRole('button', { name: 'Restore files' }));
        await waitFor(() => expect(mockJobsAPI.tailJobLog).toHaveBeenCalled());
        await chooseMode(user, 'report');
        await user.click(screen.getByRole('button', { name: 'Run scan' }));
        await waitFor(() =>
            expect(mockPostersAPI.enqueuePlexMetadataScan).toHaveBeenCalledTimes(1)
        );

        finishRestore();
        await waitFor(() =>
            expect(mockPostersAPI.enqueuePlexMetadataScan).toHaveBeenCalledTimes(2)
        );
    });

    it('a Restore before any scan starts no scan of its own', async () => {
        const user = userEvent.setup();
        scanPayload = null;
        render(<PosterCleanarrPage />);
        await chooseMode(user, 'restore');
        await user.click(screen.getByRole('button', { name: 'Restore files' }));

        await waitFor(() => expect(mockJobsAPI.tailJobLog).toHaveBeenCalled());
        await new Promise(r => setTimeout(r, 100));
        expect(mockPostersAPI.enqueuePlexMetadataScan).not.toHaveBeenCalled();
    });

    it('a cleanup the server refuses says why', async () => {
        const user = userEvent.setup();
        const why = 'Poster Cleanarr is disabled: enable it under Settings → Modules';
        mockPostersAPI.runPlexMetadataCleanup.mockRejectedValue(new Error(why));
        render(<PosterCleanarrPage />);
        await chooseMode(user, 'move');
        await user.click(await screen.findByRole('button', { name: 'Move bloat to restore' }));

        await waitFor(() => expect(toast.error).toHaveBeenCalledWith(why));
    });

    it('a Move clicked again while it runs, then failing, says so once', async () => {
        const user = userEvent.setup();
        let status = 'running';
        mockJobsAPI.tailJobLog.mockImplementation(() =>
            Promise.resolve({ data: { status, lines: '', next_offset: 0 } })
        );
        mockPostersAPI.runPlexMetadataCleanup
            .mockResolvedValueOnce({ data: { job_id: 1 } })
            .mockResolvedValueOnce({ data: { job_id: 1, deduped: true } });
        render(<PosterCleanarrPage />);
        await chooseMode(user, 'move');
        const run = await screen.findByRole('button', { name: 'Move bloat to restore' });
        await user.click(run);
        await waitFor(() => expect(toast.success).toHaveBeenCalled());
        await user.click(run);
        await waitFor(() => expect(toast.warning).toHaveBeenCalled());

        status = 'error';
        await waitFor(() => expect(toast.error).toHaveBeenCalled(), { timeout: 4000 });
        await new Promise(resolve => setTimeout(resolve, 300));
        const failures = toast.error.mock.calls.filter(([text]) => text.includes('(job #1)'));
        expect(failures).toEqual([['Move failed (job #1): see the Jobs page']]);
    }, 10000);

    it('a Restore that fails part-way still rescans, shows what came back and says so', async () => {
        const user = userEvent.setup();
        render(<PosterCleanarrPage />);
        await user.click(await screen.findByText('(unknown)'));
        await user.click(await screen.findByRole('button', { name: 'Select variant' }));
        await chooseMode(user, 'move');
        await user.click(screen.getByRole('button', { name: 'Move bloat to restore' }));
        await waitFor(() => expect(screen.queryByAltText('only_a')).not.toBeInTheDocument());

        mockJobsAPI.tailJobLog.mockResolvedValue({
            data: { status: 'error', lines: '', next_offset: 0 },
        });
        mockPostersAPI.enqueuePlexMetadataScan.mockResolvedValue({ data: { job_id: 3 } });
        refresh.mockResolvedValue(true);
        await chooseMode(user, 'restore');
        await user.click(screen.getByRole('button', { name: 'Restore files' }));
        expect(await screen.findByAltText('only_a')).toBeInTheDocument();
        expect(mockPostersAPI.enqueuePlexMetadataScan).toHaveBeenCalledTimes(1);
        expect(toast.error).toHaveBeenCalledWith('Restore failed (job #1): see the Jobs page');
    });

    it.each([
        ['move', 'Move bloat to restore'],
        ['remove', 'Delete bloat permanently'],
    ])('%s cannot run with no pass ticked', async (mode, action) => {
        const user = userEvent.setup();
        render(<PosterCleanarrPage />);
        await chooseMode(user, mode);
        await tick(user, 'Bloat');
        const run = screen.getByRole('button', { name: action });
        expect(run).toBeDisabled();
        await tick(user, 'Orphan');
        expect(run).toBeEnabled();
    });

    it('Overlays only locks while Bloat is off', async () => {
        const user = userEvent.setup();
        render(<PosterCleanarrPage />);
        await chooseMode(user, 'move');
        expect(pass('Overlays only')).toBeEnabled();
        await tick(user, 'Bloat');
        expect(pass('Overlays only')).toBeDisabled();
    });

    it('a pass announces whether it is ticked', async () => {
        const user = userEvent.setup();
        render(<PosterCleanarrPage />);
        await chooseMode(user, 'move');
        expect(pass('Bloat')).toHaveAttribute('aria-pressed', 'true');
        await tick(user, 'Bloat');
        expect(pass('Bloat')).toHaveAttribute('aria-pressed', 'false');
        await chooseMode(user, 'restore');
        expect(pass('Stale')).toHaveAttribute('aria-pressed', 'false');
    });

    it('a pass mode names the selection it scopes, and Clear drops it', async () => {
        const user = userEvent.setup();
        render(<PosterCleanarrPage />);
        await chooseMode(user, 'move');
        const bar = within(screen.getByRole('combobox').closest('section'));
        expect(bar.getByText('No selection → full library')).toBeInTheDocument();
        await user.click(await screen.findByText('(unknown)'));
        await user.click(await screen.findByRole('button', { name: 'Select variant' }));
        expect(bar.getByText('1 selected')).toBeInTheDocument();
        await user.click(bar.getByRole('button', { name: 'Clear' }));
        expect(bar.getByText('No selection → full library')).toBeInTheDocument();
    });

    it.each([
        [
            'stale and orphan',
            ['Bloat', 'Stale', 'Orphan'],
            ['every stale duplicate whose current copy is on disk', 'every orphaned asset'],
        ],
        [
            'overlay bloat',
            ['Overlays only'],
            ['every bloat variant across your entire library (Kometa overlays only)'],
        ],
    ])('the Remove confirmation lists each pass it runs: %s', async (_, ticks, items) => {
        const user = userEvent.setup();
        render(<PosterCleanarrPage />);
        await chooseMode(user, 'remove');
        for (const name of ticks) await tick(user, name);
        await user.click(screen.getByRole('button', { name: 'Delete bloat permanently' }));

        const confirm = await screen.findByRole('dialog');
        expect(
            within(confirm)
                .getAllByRole('listitem')
                .map(li => li.textContent)
        ).toEqual(items);
    });

    it.each([
        ['', [], '1 selected variant'],
        [' with Overlays only', ['Overlays only'], '1 selected variant (Kometa overlays only)'],
    ])('the Remove confirmation names the ticked variants it deletes%s', async (_, ticks, item) => {
        const user = userEvent.setup();
        render(<PosterCleanarrPage />);
        await chooseMode(user, 'remove');
        for (const name of ticks) await tick(user, name);
        await user.click(await screen.findByText('(unknown)'));
        await user.click(await screen.findByRole('button', { name: 'Select variant' }));
        await user.click(screen.getByRole('button', { name: 'Delete bloat permanently' }));

        const confirm = await screen.findByRole('dialog');
        expect(
            within(confirm)
                .getAllByRole('listitem')
                .map(li => li.textContent)
        ).toEqual([item]);
    });
});

describe('Poster Cleanarr — Kometa asset lists without Plex bundles', () => {
    const STALE = {
        rating_key: null,
        plex_title: '',
        plex_year: null,
        name: 'Gone Movie (2019) {tmdb-1}',
        canonical: 'Gone Movie (2019) {tmdb-2}',
        canonical_present: true,
        size: 10,
        folder: '/assets/Gone Movie (2019) {tmdb-1}',
    };
    const ORPHAN = { path: '/assets/Lost Movie (2017)/poster.jpg', parsed: 'x', size: 10 };

    // Plex can still hold the old scan beside a failed re-read (useApiData keeps its data).
    const GONE = { ...GHOST_A, rating_key: 7, title: 'Gone Movie', year: 2019 };
    const UNMATCHED = 'Stale duplicates without a Plex poster row';

    const showLists = (data, err) => {
        scanPayload = data;
        scanError = err;
        mockPostersAPI.enqueuePlexMetadataScan.mockResolvedValue({ data: { job_id: 3 } });
        mockPostersAPI.enqueueKometaAssetsScan.mockResolvedValue({ data: { job_id: 2 } });
        mockPostersAPI.scanKometaAssets.mockResolvedValue({
            data: { stale: [STALE], orphans: [ORPHAN] },
        });
        render(<PosterCleanarrPage />);
    };
    const expectLists = async (heading, notes) => {
        expect(await screen.findByText(ORPHAN.path)).toBeInTheDocument();
        expect(Boolean(screen.queryByText('orphaned assets: 1 (see below)'))).toBe(notes);
        expect(screen.getByRole('heading', { name: heading })).toBeInTheDocument();
        expect(screen.getByText(`→ ${STALE.canonical}`)).toBeInTheDocument();
        const claimed = screen.queryByText(/stale not matched to a Plex item/);
        expect(Boolean(claimed)).toBe(heading === UNMATCHED);
    };

    it.each([
        [
            'has no variants',
            payload([]),
            null,
            'No poster variants found. Plex metadata looks clean.',
            UNMATCHED,
            true,
        ],
        [
            'returned no scan result',
            { ...payload([]), stats: null, scan_required: true },
            null,
            /The last scan returned no result/,
            'Stale duplicates',
            false,
        ],
        [
            'cannot be read',
            null,
            new Error('Plex DB locked'),
            /Couldn.t read Plex metadata/,
            'Stale duplicates',
            false,
        ],
        [
            'cannot be re-read',
            payload([GONE]),
            new Error('Plex DB locked'),
            /Couldn.t read Plex metadata/,
            'Stale duplicates',
            true,
        ],
        [
            'cannot be re-read over a scan that matched none',
            payload([GHOST_A]),
            new Error('Plex DB locked'),
            /Couldn.t read Plex metadata/,
            'Stale duplicates',
            true,
        ],
    ])(
        'lists stale and orphaned assets when Plex metadata %s',
        async (_, data, err, state, heading, notes) => {
            const user = userEvent.setup();
            showLists(data, err);
            await user.click(screen.getByRole('button', { name: 'Run scan' }));

            expect(await screen.findByText(state)).toBeInTheDocument();
            await expectLists(heading, notes);
        }
    );

    it('lists them before any Plex scan', async () => {
        showLists(null, null);

        expect(screen.getByText('Ready to scan')).toBeInTheDocument();
        await expectLists('Stale duplicates', false);
    });

    it('keeps listing them while a Plex scan runs', async () => {
        const user = userEvent.setup();
        showLists(payload([]), null);
        await expectLists('Stale duplicates', false);
        mockJobsAPI.tailJobLog.mockReturnValue(new Promise(() => {}));
        await user.click(screen.getByRole('button', { name: 'Run scan' }));

        expect(await screen.findByText('Scanning Plex metadata...')).toBeInTheDocument();
        await expectLists('Stale duplicates', true);
    });
});

describe('Poster Cleanarr — variant tiles', () => {
    const plexVariant = (path, filename, active = false) => ({
        ...variant(path, filename, active),
        source: 'plex',
    });
    const tileOf = alt => screen.getByAltText(alt).parentElement;
    const showTiles = async variants => {
        const user = userEvent.setup();
        scanPayload = payload([{ ...GHOST_A, rating_key: 4242, title: 'Real Movie', variants }]);
        render(<PosterCleanarrPage />);
        await user.click(await screen.findByText('Real Movie'));
        await screen.findByAltText(variants[0].filename);
        return user;
    };

    it('marks each tile as unused, in use, or Plex’s own, and offers only unused ones for deletion', async () => {
        await showTiles([
            variant('/p/unused', 'unused'),
            variant('/p/in_use', 'in_use', true),
            plexVariant('/p/plex_spare', 'plex_spare'),
            plexVariant('/p/plex_in_use', 'plex_in_use', true),
        ]);
        const PLEX = 'Plex default — read-only, cannot be deleted';
        const rows = [
            [
                'unused',
                'Unused (bloat) — candidate for cleanup',
                'border-error/85',
                'bloat',
                'text-error',
                '0.75',
                'none',
                true,
            ],
            [
                'in_use',
                'Active poster in Plex',
                'border-success',
                'active',
                'text-success',
                '1',
                'none',
                false,
            ],
            [
                'plex_spare',
                PLEX,
                'border-border-strong',
                'plex',
                'text-fg-subtle',
                '1',
                'grayscale(0.3)',
                false,
            ],
            // Plex's own poster in use: framed as Plex's, badged as in use.
            [
                'plex_in_use',
                PLEX,
                'border-border-strong',
                'active',
                'text-success',
                '1',
                'grayscale(0.3)',
                false,
            ],
        ];
        for (const [alt, title, border, badge, badgeColour, opacity, filter, deletable] of rows) {
            const tile = tileOf(alt);
            expect(tile).toHaveAttribute('title', title);
            expect(tile).toHaveClass(border);
            expect(within(tile).getByText(badge)).toHaveClass(badgeColour);
            expect(screen.getByAltText(alt)).toHaveStyle({ opacity, filter });
            const box = within(tile).queryByRole('button', { name: 'Select variant' });
            expect(box !== null).toBe(deletable);
        }
    });

    it('ticking an unused tile selects it without opening its preview', async () => {
        const user = await showTiles([variant('/p/unused', 'unused')]);
        const tile = tileOf('unused');
        await user.click(within(tile).getByRole('button', { name: 'Select variant' }));

        const box = within(tile).getByRole('button', { name: 'Deselect variant' });
        expect(box).toHaveTextContent('check');
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

        await user.click(box);
        expect(within(tile).getByRole('button', { name: 'Select variant' })).toHaveTextContent('');
    });
});

describe('Poster Cleanarr — left pane and detail counts', () => {
    const MOVIE = {
        ...GHOST_A,
        bundle_path: '/plex/Metadata/Movies/r/real.bundle',
        rating_key: 4242,
        title: 'Real Movie',
        metadata_type_label: 'movie',
        variants: [variant('/plex/.../real/only_real', 'only_real')],
    };
    const SHOW = {
        ...GHOST_B,
        bundle_path: '/plex/Metadata/TV Shows/s/show.bundle',
        rating_key: 77,
        title: 'My Show',
        metadata_type_label: 'show',
        variants: [
            variant('/plex/Metadata/TV Shows/s/show.bundle/Uploads/posters/seasons/1/s1_p', 's1_p'),
        ],
    };

    it('lists only the picked type', async () => {
        const user = userEvent.setup();
        scanPayload = payload([MOVIE, SHOW]);
        render(<PosterCleanarrPage />);
        await screen.findByText('Real Movie');

        await user.click(screen.getByRole('button', { name: 'Shows' }));
        expect(screen.getByText('My Show')).toBeInTheDocument();
        expect(screen.queryByText('Real Movie')).not.toBeInTheDocument();

        await user.click(screen.getByRole('button', { name: 'Movies' }));
        expect(screen.getByText('Real Movie')).toBeInTheDocument();
        expect(screen.queryByText('My Show')).not.toBeInTheDocument();
    });

    it('lists only titles matching the search, and says when none do', async () => {
        const user = userEvent.setup();
        scanPayload = payload([MOVIE, SHOW]);
        render(<PosterCleanarrPage />);
        const box = await screen.findByPlaceholderText('Search titles…');

        await user.type(box, 'real');
        expect(screen.getByText('Real Movie')).toBeInTheDocument();
        expect(screen.queryByText('My Show')).not.toBeInTheDocument();

        await user.clear(box);
        await user.type(box, 'zzz');
        expect(screen.getByText('No matches')).toBeInTheDocument();
    });

    it("expands a show's seasons from its chevron", async () => {
        const user = userEvent.setup();
        scanPayload = payload([MOVIE, SHOW]);
        render(<PosterCleanarrPage />);
        await screen.findByText('My Show');
        expect(screen.queryByText('Season 1')).not.toBeInTheDocument();

        await user.click(screen.getByRole('button', { name: 'Expand' }));
        expect(screen.getByText('Season 1')).toBeInTheDocument();
    });

    it("counts the selected item's stale duplicates in its header", async () => {
        const user = userEvent.setup();
        mockPostersAPI.scanKometaAssets.mockResolvedValue({
            data: {
                stale: [
                    {
                        rating_key: 4242,
                        plex_title: 'Real Movie',
                        plex_year: null,
                        name: 'Real Movie [tmdb-1]',
                        canonical: 'Real Movie',
                        canonical_present: true,
                        size: 10,
                        folder: '/assets/Real Movie [tmdb-1]',
                    },
                ],
                orphans: [],
            },
        });
        scanPayload = payload([MOVIE, SHOW]);
        render(<PosterCleanarrPage />);

        await user.click(await screen.findByText('Real Movie'));
        const header = (await screen.findByRole('heading', { name: 'Real Movie' })).closest(
            'header'
        );
        expect(await within(header).findByText('1 stale duplicate')).toBeInTheDocument();
    });
});

describe('Poster Cleanarr — detail pane counts and actions', () => {
    const B = '/plex/Metadata/TV Shows/s/show.bundle';
    const SHOW = {
        ...GHOST_A,
        bundle_path: B,
        rating_key: 77,
        title: 'My Show',
        metadata_type_label: 'show',
        variants: [
            variant(`${B}/Uploads/posters/active_p`, 'active_p', true),
            variant(`${B}/Uploads/posters/bloat_p`, 'bloat_p'),
            { ...variant(`${B}/Contents/_stored/plex_p`, 'plex_p'), source: 'plex' },
            variant(`${B}/Uploads/posters/seasons/1/s1_a`, 's1_a'),
            variant(`${B}/Uploads/posters/seasons/1/s1_b`, 's1_b'),
        ],
    };
    const stale = n => ({
        rating_key: 77,
        plex_title: 'My Show',
        plex_year: null,
        name: `My Show ${n} [tvdb-1]`,
        canonical: 'My Show',
        canonical_present: true,
        size: 10,
        folder: `/assets/My Show ${n} [tvdb-1]`,
    });
    const openShow = async user => {
        render(<PosterCleanarrPage />);
        await user.click(await screen.findByText('My Show'));
        return (await screen.findByRole('heading', { name: 'My Show' })).closest('header');
    };

    beforeEach(() => {
        scanPayload = payload([SHOW]);
    });

    it('reads every segment of the counts line, spaced', async () => {
        const user = userEvent.setup();
        mockPostersAPI.scanKometaAssets.mockResolvedValue({
            data: { stale: [stale(1), stale(2)], orphans: [] },
        });
        const header = await openShow(user);
        await within(header).findByText('2 stale duplicates');
        expect(header.querySelector('.font-mono').textContent).toBe(
            '3 variants · 1 active · 1 bloat here · 2 stale duplicates · 3 in subtree · 1 plex · 1.0 KB reclaimable'
        );
    });

    it('Select all bloat ticks only the unused upload, not Plex’s own or the active one', async () => {
        const user = userEvent.setup();
        await openShow(user);
        expect(screen.getByText('1 bloat available')).toBeInTheDocument();
        await user.click(screen.getByRole('button', { name: 'Select all bloat' }));
        expect(screen.getByText('1 selected')).toBeInTheDocument();
    });

    it('offers Make active only while exactly one variant is ticked', async () => {
        const user = userEvent.setup();
        render(<PosterCleanarrPage />);
        await user.click(await screen.findByRole('button', { name: 'Expand' }));
        await user.click(screen.getByText('Season 1'));
        await screen.findByAltText('s1_a');
        const promote = screen.getByRole('button', { name: /Make active & delete rest/i });
        const [boxA, boxB] = screen.getAllByRole('button', { name: 'Select variant' });

        expect(promote).toBeDisabled();
        await user.click(boxA);
        expect(promote).toBeEnabled();
        await user.click(boxB);
        expect(promote).toBeDisabled();
    });
});

describe('Poster Cleanarr — toolbar notes and confirms', () => {
    const R = '/plex/Metadata/Movies/r/real.bundle/Uploads/posters';
    const MOVIE = {
        ...GHOST_A,
        bundle_path: '/plex/Metadata/Movies/r/real.bundle',
        rating_key: 4242,
        title: 'Real Movie',
        metadata_type_label: 'movie',
        variants: [
            variant(`${R}/a_p`, 'a_p', true),
            variant(`${R}/b1`, 'b1'),
            variant(`${R}/b2`, 'b2'),
        ],
    };
    const confirmDialog = title => screen.getByText(title).closest('[role="dialog"]');

    beforeEach(() => {
        scanPayload = payload([MOVIE]);
    });

    it('notes the PhotoTranscoder cache and the orphaned assets', async () => {
        scanPayload = { ...payload([MOVIE]), transcoder: { count: 1200, size_bytes: 2048 } };
        mockPostersAPI.scanKometaAssets.mockResolvedValue({
            data: { stale: [], orphans: [{ path: '/assets/Lost (2017)/poster.jpg', size: 10 }] },
        });
        render(<PosterCleanarrPage />);

        expect(await screen.findByText('orphaned assets: 1 (see below)')).toBeInTheDocument();
        expect(screen.getByText('1,200 files · 2.0 KB')).toBeInTheDocument();
        expect(screen.getByText('Clean from Plex Maintenance →')).toBeInTheDocument();
    });

    it('promotes the ticked variant and deletes the rest once confirmed', async () => {
        const user = userEvent.setup();
        render(<PosterCleanarrPage />);
        await user.click(await screen.findByText('Real Movie'));
        const tile = (await screen.findByAltText('b1')).closest('.relative');
        await user.click(within(tile).getByRole('button', { name: 'Select variant' }));
        await user.click(screen.getByRole('button', { name: /Make active & delete rest/i }));

        const promote = confirmDialog('Promote variant and delete rest?');
        expect(within(promote).getByText('Real Movie')).toBeInTheDocument();
        await user.click(
            within(promote).getByRole('button', { name: /Make active & delete rest/i })
        );
        await waitFor(() =>
            expect(toast.success).toHaveBeenCalledWith('Promoted active; deleted 2 variants')
        );
        expect(mockPostersAPI.setPlexMetadataActive).toHaveBeenCalledWith(4242, `${R}/b1`);
        expect(mockPostersAPI.deletePlexMetadataVariant.mock.calls.map(c => c[0]).sort()).toEqual([
            `${R}/a_p`,
            `${R}/b2`,
        ]);
    });

    it("makes a previewed variant Plex's active poster once confirmed", async () => {
        const user = userEvent.setup();
        render(<PosterCleanarrPage />);
        await user.click(await screen.findByText('Real Movie'));
        await user.click(await screen.findByAltText('b2'));
        await user.click(await screen.findByRole('button', { name: 'Make active in Plex' }));

        const confirm = confirmDialog('Make active in Plex?');
        expect(within(confirm).getByText('Real Movie')).toBeInTheDocument();
        await user.click(within(confirm).getByRole('button', { name: 'Make active' }));
        await waitFor(() =>
            expect(toast.success).toHaveBeenCalledWith('Active poster updated in Plex')
        );
        expect(mockPostersAPI.setPlexMetadataActive).toHaveBeenCalledWith(4242, `${R}/b2`);
    });

    const NO_PLEX =
        'Poster Cleanarr has no Plex instance: pick one in Settings → Modules → Poster Cleanarr → Plex Instances';
    // What core.js throws for the server's 400
    const refused = (message, code) =>
        Object.assign(new Error(message), {
            status: code ? 400 : 500,
            data: { success: false, message, error_code: code },
        });
    const makeActive = async user => {
        render(<PosterCleanarrPage />);
        await user.click(await screen.findByText('Real Movie'));
        await user.click(await screen.findByAltText('b2'));
        await user.click(await screen.findByRole('button', { name: 'Make active in Plex' }));
        const confirm = confirmDialog('Make active in Plex?');
        await user.click(within(confirm).getByRole('button', { name: 'Make active' }));
    };

    it('says which setting to fix when Make active finds no Plex instance', async () => {
        const user = userEvent.setup();
        mockPostersAPI.setPlexMetadataActive.mockRejectedValue(
            refused(NO_PLEX, 'NO_PLEX_INSTANCE')
        );

        await makeActive(user);

        await waitFor(() => expect(toast.error).toHaveBeenCalledWith(NO_PLEX));
    });

    it('keeps the plain failure for any other Make active error', async () => {
        const user = userEvent.setup();
        mockPostersAPI.setPlexMetadataActive.mockRejectedValue(
            refused('Error setting active poster', 'SET_ACTIVE_ERROR')
        );

        await makeActive(user);

        await waitFor(() =>
            expect(toast.error).toHaveBeenCalledWith('Failed to update active poster')
        );
    });

    it('says which setting to fix, and deletes nothing, when the promote finds no Plex', async () => {
        const user = userEvent.setup();
        mockPostersAPI.setPlexMetadataActive.mockRejectedValue(
            refused(NO_PLEX, 'NO_PLEX_INSTANCE')
        );
        render(<PosterCleanarrPage />);
        await user.click(await screen.findByText('Real Movie'));
        const tile = (await screen.findByAltText('b1')).closest('.relative');
        await user.click(within(tile).getByRole('button', { name: 'Select variant' }));
        await user.click(screen.getByRole('button', { name: /Make active & delete rest/i }));

        const promote = confirmDialog('Promote variant and delete rest?');
        await user.click(
            within(promote).getByRole('button', { name: /Make active & delete rest/i })
        );

        await waitFor(() => expect(toast.error).toHaveBeenCalledWith(NO_PLEX));
        expect(mockPostersAPI.deletePlexMetadataVariant).not.toHaveBeenCalled();
    });
});

describe('Poster Cleanarr — folders a scan could not list', () => {
    const SKIPPED =
        "Could not list 1 folder(s) in Plex's Metadata, such as /plex/Metadata/Movies/b " +
        '(Permission denied); their images were skipped.';

    it('says so beside what the scan found', async () => {
        scanPayload = { ...payload([GHOST_A]), warnings: [SKIPPED] };
        render(<PosterCleanarrPage />);

        expect(await screen.findByText(SKIPPED)).toBeInTheDocument();
    });

    it('does not call a scan that skipped folders clean', async () => {
        const user = userEvent.setup();
        scanPayload = { ...payload([]), warnings: [SKIPPED] };
        mockPostersAPI.enqueuePlexMetadataScan.mockResolvedValue({ data: { job_id: 3 } });
        mockPostersAPI.enqueueKometaAssetsScan.mockResolvedValue({ data: { job_id: 2 } });
        render(<PosterCleanarrPage />);
        await user.click(screen.getByRole('button', { name: 'Run scan' }));

        expect(
            await screen.findByText('No poster variants found in the folders that could be listed.')
        ).toBeInTheDocument();
        expect(screen.getByText(SKIPPED)).toBeInTheDocument();
        expect(screen.queryByText(/looks clean/)).not.toBeInTheDocument();
    });

    it('shows them in a status region that was there before the scan', async () => {
        const user = userEvent.setup();
        scanPayload = { ...payload([]), warnings: [SKIPPED] };
        mockPostersAPI.enqueuePlexMetadataScan.mockResolvedValue({ data: { job_id: 3 } });
        mockPostersAPI.enqueueKometaAssetsScan.mockResolvedValue({ data: { job_id: 2 } });
        render(<PosterCleanarrPage />);
        const regions = screen.getAllByRole('status');
        await user.click(screen.getByRole('button', { name: 'Run scan' }));

        const line = await screen.findByText(SKIPPED);
        expect(regions).toContain(line.closest('[role="status"]'));
    });
});

describe('Poster Cleanarr — a scan warning shows only with its scan', () => {
    const SKIPPED = "Could not list 1 folder(s) in Plex's Metadata; their images were skipped.";

    it.each([
        [
            'beside a failed read',
            [GHOST_A],
            new Error('Plex DB locked'),
            /Couldn.t read Plex metadata/,
        ],
        ['before a scan is shown', [], null, 'Ready to scan'],
    ])('is not shown %s', async (_, bundles, err, state) => {
        scanPayload = { ...payload(bundles), warnings: [SKIPPED] };
        scanError = err;
        render(<PosterCleanarrPage />);

        expect(await screen.findByText(state)).toBeInTheDocument();
        expect(screen.queryByText(SKIPPED)).not.toBeInTheDocument();
    });
});
