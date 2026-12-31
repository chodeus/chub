import { render as rtlRender, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { UIStateProvider } from '../../contexts/UIStateContext.jsx';

// Modal reads useUIState, so every render needs the provider.
const render = ui => rtlRender(ui, { wrapper: UIStateProvider });

// Every mock is hoisted above the import of the page under test.
const mockPostersAPI = {
    fetchUnmatchedDetails: vi.fn(),
    fetchUnmatchedArtwork: vi.fn(),
    fetchArtworkCandidates: vi.fn(),
    fetchRecentlyMatched: vi.fn(),
    setMatchIgnored: vi.fn(),
    fetchMatchCandidates: vi.fn(),
    applyMatch: vi.fn(),
    fetchOnlinePictures: vi.fn(),
    applyOnlinePicture: vi.fn(),
    getThumbnailUrl: vi.fn(() => ''),
};

vi.mock('../../utils/api/posters.js', () => ({ postersAPI: mockPostersAPI }));
const mockConfigAPI = { updateConfig: vi.fn() };
vi.mock('../../utils/api/config.js', () => ({ configAPI: mockConfigAPI }));
vi.mock('../../utils/api/system.js', () => ({ systemAPI: { resetPosterMatches: vi.fn() } }));
vi.mock('../../hooks/useStreamToken.js', () => ({ useStreamToken: () => null }));
let rowAction = null;
vi.mock('../../extensions/index.js', () => ({
    extensionCapability: () => item => rowAction && rowAction(item),
}));
vi.mock('react-router', () => ({
    Link: ({ children, to, ...rest }) => (
        <a href={to} {...rest}>
            {children}
        </a>
    ),
}));

const toast = { success: vi.fn(), error: vi.fn() };
vi.mock('../../contexts/ToastContext.jsx', () => ({ useToast: () => toast }));
const mockModulesAPI = { fetchRunStates: vi.fn() };
vi.mock('../../utils/api/modules.js', () => ({ modulesAPI: mockModulesAPI }));
let runStatesPayload = null;

// The page calls useApiData three times; only the first (unmatched details)
// carries the fixture. Keyed on apiFunction so order changes don't break this.
let unmatchedPayload = null;
let artworkPayload = null;
let detailsError = null;
let runStatesError = null;
const refresh = vi.fn();
vi.mock('../../hooks/useApiData.js', () => ({
    useApiData: ({ apiFunction }) => ({
        data:
            apiFunction === mockPostersAPI.fetchUnmatchedDetails
                ? { data: unmatchedPayload }
                : apiFunction === mockPostersAPI.fetchUnmatchedArtwork
                  ? { data: artworkPayload }
                  : apiFunction === mockModulesAPI.fetchRunStates
                    ? { data: runStatesPayload }
                    : null,
        isLoading: false,
        error:
            apiFunction === mockPostersAPI.fetchUnmatchedDetails
                ? detailsError
                : apiFunction === mockModulesAPI.fetchRunStates
                  ? runStatesError
                  : null,
        refresh,
    }),
}));

const UnmatchedAssetsPage = (await import('./UnmatchedAssetsPage.jsx')).default;

/** The shape backend group_assets() + calculate_stats() actually emit: movies and
 *  collections keep the whole media_cache row, series are aggregates carrying one
 *  target per row. The summary totals are load-bearing — the page hides the whole
 *  view behind `hasData`, which needs a non-zero total. */
const payload = ({ movies = [], series = [], collections = [] } = {}) => ({
    unmatched: { movies, series, collections },
    summary: {
        movies: { total: movies.length, unmatched: movies.length, percent_complete: 0 },
        series: { total: series.length, unmatched: series.length, percent_complete: 0 },
        seasons: { total: 0, unmatched: 0, percent_complete: 0 },
        collections: {
            total: collections.length,
            unmatched: collections.length,
            percent_complete: 0,
        },
    },
    needs_review: [],
    ignored: [],
    locked: [],
});

const A_MOVIE = {
    id: 1,
    title: 'Blade Runner 2049',
    year: 2017,
    asset_type: 'movie',
    instance_name: 'radarr',
    tmdb_id: 335984,
};

/** Foundation: missing its show poster plus S01 and S02 — three media_cache rows. */
const A_SERIES = {
    title: 'Foundation',
    year: 2021,
    instance_name: 'sonarr',
    asset_type: 'series',
    tvdb_id: 370377,
    missing_main_poster: true,
    missing_seasons: [1, 2],
    targets: [
        { id: 20, season_number: null },
        { id: 21, season_number: 1 },
        { id: 22, season_number: 2 },
    ],
};

// Matches only the row Ignore control, in both of its label forms.
const IGNORE_BTN = /^Ignore (this item|— choose what to hide)$/;
const ignoreButtonsIn = () => screen.queryAllByRole('button', { name: IGNORE_BTN });

/** Every setMatchIgnored call as [id, payload], id-ordered — asserting on whole
 *  calls catches a wrong `ignored` value that an id-only check would miss. */
const sortedIgnoreCalls = () =>
    [...mockPostersAPI.setMatchIgnored.mock.calls].sort((a, b) => a[0] - b[0]);

const online = own => ({ pictures: [], silent: [], without_key: [], ...own });

beforeEach(() => {
    unmatchedPayload = null;
    artworkPayload = null;
    rowAction = null;
    mockPostersAPI.setMatchIgnored.mockResolvedValue({});
    mockPostersAPI.fetchMatchCandidates.mockResolvedValue({ data: { candidates: [] } });
    mockPostersAPI.fetchOnlinePictures.mockResolvedValue({ data: online() });
});

describe('Unmatched tab — row actions', () => {
    it('renders Ignore on a series row (the reported bug: it only rendered on movies)', () => {
        unmatchedPayload = payload({ movies: [A_MOVIE], series: [A_SERIES] });
        render(<UnmatchedAssetsPage />);

        expect(screen.getByText('Blade Runner 2049')).toBeInTheDocument();
        expect(screen.getByText('Foundation')).toBeInTheDocument();
        // One per row. Before the fix the series row rendered none, because the
        // backend dropped its media_cache id and the gate was `item.id != null`.
        expect(ignoreButtonsIn()).toHaveLength(2);
    });

    it('renders neither Ignore nor Match for a row the backend gave no targets', () => {
        unmatchedPayload = payload({ series: [{ ...A_SERIES, targets: [] }] });
        render(<UnmatchedAssetsPage />);

        // Positive control first — without it a typo'd query or a row that
        // failed to render would satisfy the absence assertions vacuously.
        expect(screen.getByText('Foundation')).toBeInTheDocument();
        expect(ignoreButtonsIn()).toHaveLength(0);
        // Match shares the gate. Rendering it without an id is the original
        // bug's other half: it requested /posters/match/undefined/candidates
        // and the swallowed 422 read as "nothing in your cache".
        expect(screen.queryByRole('button', { name: 'Match' })).not.toBeInTheDocument();
    });

    it('renders Match on a row that does have targets', () => {
        unmatchedPayload = payload({ series: [A_SERIES] });
        render(<UnmatchedAssetsPage />);
        expect(screen.getByRole('button', { name: 'Match' })).toBeInTheDocument();
    });

    it('ignores a single-target row straight from the button, with no picker', async () => {
        const user = userEvent.setup();
        unmatchedPayload = payload({ movies: [A_MOVIE] });
        render(<UnmatchedAssetsPage />);

        await user.click(ignoreButtonsIn()[0]);

        expect(mockPostersAPI.setMatchIgnored).toHaveBeenCalledTimes(1);
        expect(mockPostersAPI.setMatchIgnored).toHaveBeenCalledWith(1, {
            kind: 'media',
            ignored: true,
        });
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });

    it('sends kind=collection for a collection row', async () => {
        const user = userEvent.setup();
        unmatchedPayload = payload({
            collections: [{ id: 9, title: 'John Wick Collection', asset_type: 'collection' }],
        });
        render(<UnmatchedAssetsPage />);

        await user.click(ignoreButtonsIn()[0]);

        expect(mockPostersAPI.setMatchIgnored).toHaveBeenCalledWith(9, {
            kind: 'collection',
            ignored: true,
        });
    });
});

/** The IDs cell of the row that shows `title`: the sixth column. */
const idsCell = title => within(screen.getByText(title).closest('tr')).getAllByRole('cell')[5];

describe('CL2K link', () => {
    beforeEach(() => {
        rowAction = item => ({
            to: `/poster/cl2k-maker?tmdb_id=${item.tmdb_id}`,
            title: 'Make a CL2K poster',
            ariaLabel: 'Make a CL2K poster',
            icon: 'wallpaper',
        });
    });

    /** A control's classes, without its text colour. */
    const shapeOf = el =>
        [...el.classList].filter(c => !/^(hover:)?text-(fg|source|accent)/.test(c));

    const expectSameShape = button => {
        const link = screen.getByRole('link', { name: 'Make a CL2K poster' });
        expect(link).toHaveAttribute('href', '/poster/cl2k-maker?tmdb_id=335984');
        expect(link).toHaveTextContent('wallpaper');
        expect(link).toHaveClass('no-underline');
        expect(shapeOf(link)).toEqual(shapeOf(button));
    };

    it('has the shape of the Ignore button beside it in the poster list', () => {
        unmatchedPayload = payload({ movies: [A_MOVIE] });
        render(<UnmatchedAssetsPage />);

        expectSameShape(ignoreButtonsIn()[0]);
    });

    it('has the shape of the buttons beside it in the artwork list', async () => {
        const user = userEvent.setup();
        unmatchedPayload = payload({ movies: [A_MOVIE] });
        artworkPayload = {
            types: { logo: { total: 1, missing: 1, percent_complete: 0 } },
            media: { unmatched: [{ ...A_MOVIE, missing: ['logo'] }] },
        };
        render(<UnmatchedAssetsPage />);
        await user.click(screen.getByRole('radio', { name: /^Additional artwork/ }));

        expectSameShape(screen.getByRole('button', { name: 'Choose artwork' }));
    });
});

describe('Unmatched tab — music', () => {
    const AN_ARTIST = {
        id: 30,
        title: 'Queen',
        parent_title: null,
        year: null,
        asset_type: 'artist',
        instance_name: 'lidarr',
        musicbrainz_id: 'q',
    };
    const AN_ALBUM = {
        ...AN_ARTIST,
        id: 31,
        title: 'Jazz',
        parent_title: 'Queen',
        asset_type: 'album',
        musicbrainz_id: 'q3',
    };
    const withMusic = () => {
        const base = payload({ movies: [A_MOVIE] });
        const count = { total: 2, unmatched: 1, percent_complete: 50 };
        return {
            ...base,
            unmatched: { ...base.unmatched, artists: [AN_ARTIST], albums: [AN_ALBUM] },
            summary: { ...base.summary, artists: count, albums: count },
        };
    };
    const rowOf = title => screen.getByText(title, { selector: 'a' }).closest('tr');

    it('lists artists and albums, an album with its artist', () => {
        unmatchedPayload = withMusic();
        render(<UnmatchedAssetsPage />);

        expect(within(rowOf('Queen')).getByText('Artist')).toBeInTheDocument();
        expect(within(rowOf('Jazz')).getByText('Album')).toBeInTheDocument();
        expect(within(rowOf('Jazz')).getByText('Queen')).toBeInTheDocument();
    });

    it('links an artist and an album to their MusicBrainz pages', () => {
        unmatchedPayload = withMusic();
        render(<UnmatchedAssetsPage />);

        const linkIn = title => within(rowOf(title)).getByRole('link', { name: 'musicbrainz' });
        expect(linkIn('Queen')).toHaveAttribute('href', 'https://musicbrainz.org/artist/q');
        expect(linkIn('Jazz')).toHaveAttribute('href', 'https://musicbrainz.org/release-group/q3');
    });

    it('offers Match and Ignore on music, but no TMDb request', async () => {
        const user = userEvent.setup();
        unmatchedPayload = withMusic();
        render(<UnmatchedAssetsPage />);

        const album = within(rowOf('Jazz'));
        expect(album.queryByRole('button', { name: /request/i })).toBeNull();
        expect(
            within(rowOf('Blade Runner 2049')).getByRole('button', { name: /request/i })
        ).toBeInTheDocument();
        await user.click(album.getByRole('button', { name: IGNORE_BTN }));
        expect(sortedIgnoreCalls()).toEqual([[31, { kind: 'media', ignored: true }]]);
        await user.click(within(rowOf('Jazz')).getByRole('button', { name: 'Match' }));
        expect(mockPostersAPI.fetchMatchCandidates).toHaveBeenLastCalledWith(31, { kind: 'media' });
        expect(screen.getByRole('dialog')).toHaveTextContent('Choose a poster — Jazz by Queen');
    });

    it('lists an artist without a background, with a pick and Ignore but no TMDb request', async () => {
        const user = userEvent.setup();
        mockPostersAPI.fetchArtworkCandidates.mockResolvedValue({ data: { candidates: [] } });
        unmatchedPayload = withMusic();
        artworkPayload = {
            types: { background: { total: 2, missing: 2, percent_complete: 0 } },
            media: {
                unmatched: [
                    { ...A_MOVIE, missing: ['background'] },
                    { ...AN_ARTIST, missing: ['background'] },
                ],
            },
        };
        render(<UnmatchedAssetsPage />);
        await user.click(screen.getByRole('radio', { name: /^Additional artwork/ }));
        await user.click(screen.getByRole('radio', { name: 'Artists' }));

        expect(screen.queryByText('Blade Runner 2049')).toBeNull();
        const artist = within(rowOf('Queen'));
        expect(artist.getByText('Artist')).toBeInTheDocument();
        expect(artist.queryByRole('button', { name: 'Copy request' })).toBeNull();
        await user.click(artist.getByRole('button', { name: 'Choose artwork' }));
        expect(mockPostersAPI.fetchArtworkCandidates).toHaveBeenLastCalledWith(30, 'background', {
            kind: 'media',
        });
        await user.click(screen.getByRole('radio', { name: 'All' }));
        expect(
            within(rowOf('Blade Runner 2049')).getByRole('button', { name: 'Copy request' })
        ).toBeInTheDocument();
    });

    it('shows all rows once the picked media type has none left', async () => {
        const user = userEvent.setup();
        unmatchedPayload = withMusic();
        const lacks = row => ({ ...row, missing: ['background'], failed: ['background'] });
        artworkPayload = {
            types: { background: { total: 2, missing: 2, percent_complete: 0 } },
            media: {
                unmatched: [lacks(AN_ARTIST), lacks(A_MOVIE)],
                needs_review: [lacks(AN_ALBUM)],
            },
        };
        render(<UnmatchedAssetsPage />);
        await user.click(screen.getByRole('radio', { name: /^Additional artwork/ }));
        await user.click(screen.getByRole('radio', { name: 'Artists' }));
        expect(screen.queryByText('Blade Runner 2049')).toBeNull();

        await user.click(screen.getByRole('radio', { name: /^Needs review/i }));
        expect(rowOf('Jazz')).toBeInTheDocument();
    });

    it('names the artist of an album and of each file in the artwork picker', async () => {
        const user = userEvent.setup();
        mockPostersAPI.fetchArtworkCandidates.mockResolvedValue({
            data: {
                candidates: [
                    { poster_id: 1, title: 'Jazz', parent_title: 'Queen', owner: 'music' },
                    { poster_id: 2, title: 'Jazz', parent_title: 'ABBA', owner: 'music' },
                ],
            },
        });
        unmatchedPayload = withMusic();
        artworkPayload = {
            types: { background: { total: 2, missing: 2, percent_complete: 0 } },
            media: {
                unmatched: [
                    { ...AN_ALBUM, missing: ['background'] },
                    { ...A_MOVIE, missing: ['background'] },
                ],
            },
        };
        render(<UnmatchedAssetsPage />);
        await user.click(screen.getByRole('radio', { name: /^Additional artwork/ }));
        await user.type(screen.getByRole('textbox', { name: 'Search titles' }), 'queen');

        expect(screen.queryByText('Blade Runner 2049')).toBeNull();
        expect(rowOf('Jazz')).toHaveTextContent('Jazz by Queen');
        await user.click(screen.getByRole('button', { name: 'Choose artwork' }));
        const dialog = screen.getByRole('dialog');
        expect(dialog).toHaveTextContent('Choose artwork — Jazz by Queen');
        expect(await within(dialog).findByText('Jazz by ABBA')).toBeInTheDocument();
        expect(within(dialog).queryByText('music')).toBeNull();
    });

    it('names the artist of each cover in the picker, not the folder they share', async () => {
        const user = userEvent.setup();
        const cover = { title: 'Greatest Hits', owner: 'Greatest Hits', would_match: false };
        mockPostersAPI.fetchMatchCandidates.mockResolvedValue({
            data: {
                candidates: [
                    { ...cover, poster_id: 1, parent_title: 'Queen' },
                    { ...cover, poster_id: 2, parent_title: 'ABBA' },
                ],
            },
        });
        unmatchedPayload = withMusic();
        render(<UnmatchedAssetsPage />);

        await user.click(within(rowOf('Jazz')).getByRole('button', { name: 'Match' }));

        const dialog = within(screen.getByRole('dialog'));
        expect(await dialog.findByText('Queen')).toBeInTheDocument();
        expect(dialog.getByText('ABBA')).toBeInTheDocument();
    });

    const openPicker = async title => {
        const user = userEvent.setup();
        unmatchedPayload = withMusic();
        render(<UnmatchedAssetsPage />);
        await user.click(within(rowOf(title)).getByRole('button', { name: 'Match' }));
        return { user, dialog: within(screen.getByRole('dialog')) };
    };
    const FAN = { source: 'fanart', name: 'fanart.tv', url: 'https://assets.fanart.tv/q.jpg' };
    const ADB = { source: 'audiodb', name: 'TheAudioDB', url: 'https://theaudiodb.com/q.jpg' };

    it('applies the online picture that is clicked and says what CHUB answers', async () => {
        mockPostersAPI.fetchOnlinePictures.mockResolvedValue({
            data: online({ pictures: [FAN, ADB] }),
        });
        const message = 'Picture saved and locked, but not in Plex yet: Plex did not answer';
        mockPostersAPI.applyOnlinePicture.mockResolvedValue({ message, data: { applied: false } });
        const { user, dialog } = await openPicker('Queen');
        expect(mockPostersAPI.fetchOnlinePictures.mock.calls[0][0]).toBe(30);
        expect(await dialog.findByAltText('From fanart.tv')).toHaveAttribute('src', FAN.url);

        await user.click(dialog.getByRole('button', { name: /TheAudioDB/ }));

        expect(mockPostersAPI.applyOnlinePicture).toHaveBeenCalledWith(30, ADB);
        expect(mockPostersAPI.applyMatch).not.toHaveBeenCalled();
        await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
        expect(toast.success).toHaveBeenCalledWith(message);
        expect(refresh).toHaveBeenCalled();
    });

    it('stays open and says why when an online picture is refused', async () => {
        mockPostersAPI.fetchOnlinePictures.mockResolvedValue({ data: online({ pictures: [FAN] }) });
        mockPostersAPI.applyOnlinePicture.mockRejectedValue(new Error('fanart.tv did not answer'));
        const { user, dialog } = await openPicker('Jazz');

        await user.click(await dialog.findByRole('button', { name: /fanart\.tv/ }));

        expect(toast.error).toHaveBeenCalledWith('fanart.tv did not answer');
        expect(dialog.getByRole('button', { name: /fanart\.tv/ })).toBeEnabled();
    });

    it.each([
        [online(), 'No online source that CHUB can ask has a picture.'],
        [online({ silent: ['fanart.tv'] }), 'No answer from fanart.tv. Try again later.'],
        [
            online({ without_key: ['fanart.tv', 'TheAudioDB'] }),
            'For pictures from fanart.tv and TheAudioDB, enter a working key under Settings → General.',
        ],
    ])('says why there is no online picture: %o', async (data, text) => {
        mockPostersAPI.fetchOnlinePictures.mockResolvedValue({ data });
        const { dialog } = await openPicker('Queen');
        expect(await dialog.findByText(text)).toBeInTheDocument();
        if (data.silent.length)
            expect(dialog.queryByText(/No online source that CHUB can ask/)).toBeNull();
    });

    it('says when the online pictures cannot be loaded', async () => {
        mockPostersAPI.fetchOnlinePictures.mockRejectedValue(new Error('Request timeout'));
        const { dialog } = await openPicker('Queen');
        expect(await dialog.findByText(/online pictures: Request timeout/)).toBeInTheDocument();
    });

    it('stops asking for online pictures when the picker is closed', async () => {
        mockPostersAPI.fetchOnlinePictures.mockReturnValue(new Promise(() => {}));
        const { user } = await openPicker('Queen');
        const [, signal] = mockPostersAPI.fetchOnlinePictures.mock.calls[0];
        expect(signal.aborted).toBe(false);
        await user.keyboard('{Escape}');
        await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
        expect(signal.aborted).toBe(true);
    });

    it('has no online pictures for a film', async () => {
        const { dialog } = await openPicker('Blade Runner 2049');
        await waitFor(() => expect(mockPostersAPI.fetchMatchCandidates).toHaveBeenCalled());
        expect(dialog.queryByText('Online pictures')).toBeNull();
        expect(mockPostersAPI.fetchOnlinePictures).not.toHaveBeenCalled();
    });

    it('finds an album by its artist', async () => {
        const user = userEvent.setup();
        unmatchedPayload = withMusic();
        render(<UnmatchedAssetsPage />);

        await user.type(screen.getByPlaceholderText('Search unmatched…'), 'queen');

        expect(rowOf('Jazz')).toBeInTheDocument();
        expect(screen.queryByText('Blade Runner 2049')).toBeNull();
    });

    it('filters the list from the Albums card', async () => {
        const user = userEvent.setup();
        unmatchedPayload = withMusic();
        render(<UnmatchedAssetsPage />);

        await user.click(screen.getByTitle('Filter the list to albums'));

        expect(rowOf('Jazz')).toBeInTheDocument();
        expect(screen.queryByText('Blade Runner 2049')).toBeNull();
    });

    it('shows no music card or tab without music', () => {
        unmatchedPayload = payload({ movies: [A_MOVIE] });
        unmatchedPayload.summary.artists = { total: 0, unmatched: 0, percent_complete: 0 };
        unmatchedPayload.summary.albums = { total: 0, unmatched: 0, percent_complete: 0 };
        render(<UnmatchedAssetsPage />);

        expect(screen.getByTitle('Filter the list to movies')).toBeInTheDocument();
        expect(screen.queryByText('Artists')).toBeNull();
        expect(screen.queryByText('Albums')).toBeNull();
    });

    it("names an ignored album's artist", async () => {
        const user = userEvent.setup();
        unmatchedPayload = { ...withMusic(), ignored: [{ ...AN_ALBUM, type: 'album' }] };
        render(<UnmatchedAssetsPage />);

        await user.click(screen.getByRole('radio', { name: /^Ignored/ }));

        expect(rowOf('Jazz')).toHaveTextContent('Jazz by Queen');
        expect(within(rowOf('Jazz')).getByText('Album')).toBeInTheDocument();
    });
});

/** The Agency as the backend's card_coverage() lists it: 2 of its 5 episodes have a card. */
const A_CARDS_SHOW = {
    title: 'The Agency',
    year: '2024',
    instance_name: 'sonarr1',
    tmdb_id: 219971,
    tvdb_id: 430769,
    imdb_id: 'tt26656917',
    asset_type: 'episode_cards',
    placed: 2,
    total: 5,
    missing_cards: [
        { season_number: 0, missing: 1, total: 3 },
        { season_number: 2, missing: 2, total: 2 },
    ],
};

describe('Unmatched tab — episode cards', () => {
    const withCards = (shows = [A_CARDS_SHOW]) => {
        const base = payload({ movies: [A_MOVIE], series: [A_SEASON] });
        const count = { total: 5, unmatched: 3, percent_complete: 40 };
        return {
            ...base,
            unmatched: { ...base.unmatched, episode_cards: shows },
            summary: { ...base.summary, episode_cards: count },
        };
    };
    const rowOf = title => screen.getByText(title, { selector: 'a' }).closest('tr');

    it('lists a show with the episodes it has no card for, season by season', () => {
        unmatchedPayload = withCards();
        render(<UnmatchedAssetsPage />);

        const row = within(rowOf('The Agency'));
        expect(row.getByText('Episode cards')).toBeInTheDocument();
        expect(row.getByText('3 of 5 cards')).toBeInTheDocument();
        expect(row.getByText('No card for 1 of 3 in Specials, 2 of 2 in S02')).toBeInTheDocument();
    });

    it.each([
        [8, '1 of 9 in S08'],
        [9, '1 of 9 in S08, and more in 1 other season'],
        [30, '1 of 9 in S08, and more in 22 other seasons'],
    ])('names no more than eight of %i seasons', (count, end) => {
        const seasons = Array.from({ length: count }, (_, i) => ({
            season_number: i + 1,
            missing: 1,
            total: 9,
        }));
        unmatchedPayload = withCards([{ ...A_CARDS_SHOW, missing_cards: seasons }]);
        render(<UnmatchedAssetsPage />);

        const text = within(rowOf('The Agency')).getByText(/^No card for 1 of 9 in S01, /);
        expect(text.textContent.slice(-end.length)).toBe(end);
    });

    it('offers no poster action on it: its poster is not what is missing', () => {
        rowAction = () => ({ to: '/x', title: 'Make', ariaLabel: 'Make', icon: 'wallpaper' });
        unmatchedPayload = withCards();
        render(<UnmatchedAssetsPage />);

        expect(within(rowOf('Andor')).getAllByRole('button')).not.toHaveLength(0);
        expect(within(rowOf('Andor')).getByRole('link', { name: 'Make' })).toBeInTheDocument();
        const row = within(rowOf('The Agency'));
        expect(row.queryAllByRole('button')).toHaveLength(0);
        expect(row.queryByRole('link', { name: 'Make' })).toBeNull();
    });

    it('filters the list from its own summary card', async () => {
        const user = userEvent.setup();
        unmatchedPayload = withCards();
        render(<UnmatchedAssetsPage />);

        await user.click(screen.getByTitle('Filter the list to episode cards'));

        expect(rowOf('The Agency')).toBeInTheDocument();
        expect(screen.queryByText('Andor')).toBeNull();
    });

    it('sorts by the number of cards missing', async () => {
        unmatchedPayload = withCards([
            { ...A_CARDS_SHOW, title: 'Severance', placed: 1, total: 10 },
            A_CARDS_SHOW,
        ]);
        render(<UnmatchedAssetsPage />);
        await userEvent.click(screen.getByTitle('Filter the list to episode cards'));

        const order = () =>
            [...rowOf('The Agency').closest('tbody').rows].map(
                row => within(row).getAllByRole('link')[0].textContent
            );
        await userEvent.click(screen.getByRole('button', { name: 'Sort by Missing' }));
        expect(order()).toEqual(['The Agency', 'Severance']);
        await userEvent.click(screen.getByRole('button', { name: 'Sort by Missing' }));
        expect(order()).toEqual(['Severance', 'The Agency']);
    });

    it('shows no card or tab for it when no show has one', () => {
        unmatchedPayload = withCards([]);
        unmatchedPayload.summary.episode_cards = { total: 0, unmatched: 0, percent_complete: 0 };
        render(<UnmatchedAssetsPage />);

        expect(screen.getByTitle('Filter the list to movies')).toBeInTheDocument();
        expect(screen.queryByText('Episode cards')).toBeNull();
    });
});

describe('Show and count', () => {
    const ALL = ['movies', 'series', 'seasons'];
    const chips = () => within(screen.getByRole('group', { name: 'Types to show and count' }));
    const pressed = () =>
        chips()
            .queryAllByRole('button', { pressed: true })
            .map(chip => chip.textContent);
    /** The details with the `hidden` types out of the counts, and no movie listed if hidden. */
    const hiding = (...hidden) => {
        const base = payload({ movies: [A_MOVIE], series: [A_SERIES] });
        const shown = Object.entries(base.summary).filter(([key]) => !hidden.includes(key));
        return {
            ...base,
            unmatched: { ...base.unmatched, ...(hidden.includes('movies') && { movies: [] }) },
            summary: Object.fromEntries(shown),
            types: ALL,
            hidden_types: hidden,
        };
    };

    beforeEach(() => {
        detailsError = null;
        refresh.mockReset().mockResolvedValue(true);
        toast.error.mockClear();
        mockConfigAPI.updateConfig.mockReset().mockResolvedValue({});
    });

    it('offers the types there are, the counted ones pressed', () => {
        unmatchedPayload = hiding('seasons');
        render(<UnmatchedAssetsPage />);

        const offered = chips().getAllByRole('button');
        expect(offered.map(chip => chip.textContent)).toEqual(['Movies', 'Series', 'Seasons']);
        expect(pressed()).toEqual(['Movies', 'Series']);
    });

    it('saves a type switched off, on top of the ones already off, and reads the list again', async () => {
        unmatchedPayload = hiding('seasons');
        render(<UnmatchedAssetsPage />);

        await userEvent.click(chips().getByRole('button', { name: 'Movies' }));

        expect(mockConfigAPI.updateConfig.mock.calls).toEqual([
            [{ unmatched_assets: { hidden_types: ['seasons', 'movies'] } }],
        ]);
        expect(refresh).toHaveBeenCalledTimes(1);
    });

    it('saves a type switched back on', async () => {
        unmatchedPayload = hiding('seasons', 'movies');
        render(<UnmatchedAssetsPage />);

        await userEvent.click(chips().getByRole('button', { name: 'Seasons' }));

        expect(mockConfigAPI.updateConfig.mock.calls).toEqual([
            [{ unmatched_assets: { hidden_types: ['movies'] } }],
        ]);
    });

    it('takes no second click while the first is being saved', async () => {
        let saved;
        mockConfigAPI.updateConfig.mockReturnValue(new Promise(resolve => (saved = resolve)));
        unmatchedPayload = hiding();
        render(<UnmatchedAssetsPage />);

        await userEvent.click(chips().getByRole('button', { name: 'Movies' }));
        expect(chips().getByRole('button', { name: 'Series' })).toBeDisabled();
        saved({});

        await waitFor(() => expect(chips().getByRole('button', { name: 'Series' })).toBeEnabled());
        expect(mockConfigAPI.updateConfig).toHaveBeenCalledTimes(1);
    });

    it('says so when the choice could not be saved, and can be tried again', async () => {
        mockConfigAPI.updateConfig.mockRejectedValue(new Error('500'));
        unmatchedPayload = hiding();
        render(<UnmatchedAssetsPage />);

        await userEvent.click(chips().getByRole('button', { name: 'Movies' }));

        expect(toast.error).toHaveBeenLastCalledWith('Could not save which types to show');
        expect(refresh).not.toHaveBeenCalled();
        expect(chips().getByRole('button', { name: 'Movies' })).toBeEnabled();
    });

    it('follows the list once it is loaded again', async () => {
        unmatchedPayload = hiding();
        const { rerender } = render(<UnmatchedAssetsPage />);

        await userEvent.click(chips().getByRole('button', { name: 'Movies' }));
        unmatchedPayload = hiding('series');
        rerender(<UnmatchedAssetsPage />);

        expect(toast.error).not.toHaveBeenCalled();
        expect(pressed()).toEqual(['Movies', 'Seasons']);
    });

    it('still offers a hidden type that has nothing left', () => {
        unmatchedPayload = { ...hiding('collections'), types: [] };
        render(<UnmatchedAssetsPage />);

        const offered = chips().getAllByRole('button');
        expect(offered.map(chip => chip.textContent)).toEqual(['Collections']);
        expect(pressed()).toEqual([]);
    });

    it('lists the other types when the one the list was filtered to is switched off', async () => {
        unmatchedPayload = hiding();
        const { rerender } = render(<UnmatchedAssetsPage />);
        await userEvent.click(screen.getByTitle('Filter the list to movies'));
        expect(screen.queryByRole('link', { name: A_SERIES.title })).toBeNull();

        unmatchedPayload = hiding('movies');
        rerender(<UnmatchedAssetsPage />);

        expect(screen.getByRole('link', { name: A_SERIES.title })).toBeInTheDocument();
    });

    it('stays on series while only their seasons are switched off', async () => {
        unmatchedPayload = hiding();
        const { rerender } = render(<UnmatchedAssetsPage />);
        await userEvent.click(screen.getByTitle('Filter the list to series'));

        unmatchedPayload = hiding('seasons');
        rerender(<UnmatchedAssetsPage />);

        expect(screen.queryByRole('link', { name: A_MOVIE.title })).toBeNull();
        expect(screen.getByRole('link', { name: A_SERIES.title })).toBeInTheDocument();
    });

    it.each([
        [/^Needs Review/, /every match is confident/, /Nothing to review in the types shown/],
        [/^Locked/, /^No locked items\./, /^No locked items in the types shown\./],
        [/^Ignored/, /^No ignored items\./, /^No ignored items in the types shown\./],
    ])('says %s has nothing only for the types shown', async (tab, all, shown) => {
        const texts = [];
        for (const hidden of [[], ['movies']]) {
            unmatchedPayload = hiding(...hidden);
            const { unmount } = render(<UnmatchedAssetsPage />);
            await userEvent.click(screen.getByRole('radio', { name: tab }));
            texts.push(screen.getByText(/^(Nothing to review|No (locked|ignored) items)/));
            unmount();
        }

        expect(texts[0].textContent).toMatch(all);
        expect(texts[1].textContent).toMatch(shown);
    });

    it('shows no summary card for a hidden type', () => {
        unmatchedPayload = hiding('movies');
        render(<UnmatchedAssetsPage />);

        expect(screen.getByTitle('Filter the list to series')).toBeInTheDocument();
        expect(screen.queryByTitle('Filter the list to movies')).toBeNull();
    });

    it('does not say every item has a poster while a type is hidden', () => {
        unmatchedPayload = hiding('movies');
        unmatchedPayload.unmatched.series = [];
        const { unmount } = render(<UnmatchedAssetsPage />);
        expect(screen.getByText('Nothing unmatched in the types shown.')).toBeInTheDocument();
        unmount();

        unmatchedPayload = hiding();
        unmatchedPayload.unmatched = { movies: [], series: [], collections: [] };
        render(<UnmatchedAssetsPage />);
        expect(screen.getByText(/every tracked item has a poster/)).toBeInTheDocument();
    });

    it('says why the list is empty when every type is switched off', () => {
        unmatchedPayload = { ...hiding(...ALL), summary: {} };
        render(<UnmatchedAssetsPage />);

        expect(screen.getByText(/^Nothing to list in the types shown/)).toBeInTheDocument();
        expect(screen.queryByText(/run Poster Renamerr to match/)).toBeNull();
        expect(pressed()).toEqual([]);
    });

    it('says so when the types shown have nothing and another one is off', () => {
        unmatchedPayload = { ...hiding('series', 'seasons'), types: ALL };
        unmatchedPayload.summary = { movies: { total: 0, unmatched: 0, percent_complete: 0 } };
        render(<UnmatchedAssetsPage />);

        expect(screen.getByText(/^Nothing to list in the types shown/)).toBeInTheDocument();
        expect(screen.queryByText(/run Poster Renamerr to match/)).toBeNull();
    });

    it('keeps a choice whose reload failed while the artwork view is open', async () => {
        refresh.mockResolvedValue(false);
        unmatchedPayload = hiding();
        render(<UnmatchedAssetsPage />);
        await userEvent.click(chips().getByRole('button', { name: 'Seasons' }));

        await userEvent.click(screen.getByRole('radio', { name: /^Additional artwork/ }));
        await userEvent.click(screen.getByRole('radio', { name: /^Posters/ }));
        expect(pressed()).toEqual(['Movies', 'Series']);
        await userEvent.click(chips().getByRole('button', { name: 'Movies' }));

        expect(mockConfigAPI.updateConfig).toHaveBeenLastCalledWith({
            unmatched_assets: { hidden_types: ['seasons', 'movies'] },
        });
    });

    it('stays out of the additional artwork view, which it does not filter', async () => {
        unmatchedPayload = hiding();
        render(<UnmatchedAssetsPage />);

        await userEvent.click(screen.getByRole('radio', { name: /^Additional artwork/ }));

        expect(screen.queryByRole('group', { name: 'Types to show and count' })).toBeNull();
    });
});

describe('Summary cards — coverage', () => {
    const cardOf = label => screen.getByRole('button', { name: label, pressed: false });

    it('gives a type with no items its total and no percentage', () => {
        unmatchedPayload = payload({ movies: [A_MOVIE] });
        render(<UnmatchedAssetsPage />);

        expect(cardOf(/Movies/)).toHaveTextContent('of 1 total — 0.0% complete');
        expect(cardOf(/Collections/)).toHaveTextContent(/of 0 total$/);
    });

    it('does not read 100% with one item left', () => {
        const count = { total: 2465, unmatched: 1, percent_complete: (2464 / 2465) * 100 };
        unmatchedPayload = payload({ movies: [A_MOVIE] });
        Object.assign(unmatchedPayload.summary, { movies: count, grand_total: count });
        render(<UnmatchedAssetsPage />);

        expect(cardOf(/Movies/)).toHaveTextContent('of 2465 total — 99.9% complete');
        expect(screen.getByText(/unmatched · /)).toHaveTextContent('1 unmatched · 99.9% complete');
    });

    it('says the same on the artwork cards', async () => {
        const user = userEvent.setup();
        unmatchedPayload = payload({ movies: [A_MOVIE] });
        artworkPayload = {
            types: {
                logo: { total: 4, missing: 1, percent_complete: 75 },
                background: { total: 0, missing: 0, percent_complete: 0 },
            },
        };
        render(<UnmatchedAssetsPage />);
        await user.click(screen.getByRole('radio', { name: /^Additional artwork/ }));

        expect(cardOf(/Logos/)).toHaveTextContent('of 4 total — 75.0% complete');
        expect(cardOf(/Backgrounds/)).toHaveTextContent(/of 0 total$/);
    });
});

describe('Unmatched tab — IDs column', () => {
    const WICK = { id: 9, title: 'John Wick Collection', asset_type: 'collection' };

    it('links a collection to its TMDB collection page', () => {
        unmatchedPayload = payload({ collections: [{ ...WICK, tmdb_collection_id: 404609 }] });
        render(<UnmatchedAssetsPage />);
        const link = within(idsCell('John Wick Collection')).getByRole('link', {
            name: 'tmdb collection 404609',
        });
        expect(link).toHaveAttribute('href', 'https://www.themoviedb.org/collection/404609');
        expect(link).toHaveAttribute('target', '_blank');
    });

    it('shows a dash for a collection with no TMDB collection', () => {
        unmatchedPayload = payload({ collections: [{ ...WICK, tmdb_collection_id: null }] });
        render(<UnmatchedAssetsPage />);
        expect(idsCell('John Wick Collection')).toHaveTextContent(/^—$/);
    });

    it("shows a movie's ids as text, not links", () => {
        unmatchedPayload = payload({ movies: [A_MOVIE] });
        render(<UnmatchedAssetsPage />);
        expect(idsCell('Blade Runner 2049')).toHaveTextContent(/^tmdb 335984$/);
        expect(within(idsCell('Blade Runner 2049')).queryByRole('link')).toBeNull();
    });
});

/** The Why cell of the row that shows `title`: the fifth column. */
const whyCell = title => within(screen.getByText(title).closest('tr')).getAllByRole('cell')[4];

describe('Unmatched tab — Why column', () => {
    it("shows a movie's stored reason", () => {
        unmatchedPayload = payload({
            movies: [{ ...A_MOVIE, match_reason: 'No movie poster with this title or id' }],
        });
        render(<UnmatchedAssetsPage />);
        expect(whyCell('Blade Runner 2049')).toHaveTextContent(
            /^No movie poster with this title or id$/
        );
    });

    it("leads a series with its show poster's reason and lists every reason on hover", () => {
        const year = 'Foundation (2019): Year differs (poster 2019, item 2021)';
        const s1 = 'No Season 1 poster with this title or id';
        unmatchedPayload = payload({
            series: [
                {
                    ...A_SERIES,
                    targets: [
                        { id: 21, season_number: 1, match_reason: s1 },
                        { id: 22, season_number: 2, match_reason: year },
                        { id: 20, season_number: null, match_reason: year },
                    ],
                },
            ],
        });
        render(<UnmatchedAssetsPage />);
        const cell = whyCell('Foundation');
        expect(cell).toHaveTextContent(`${year}+1 more`);
        expect(cell.querySelector('[title]')).toHaveAttribute('title', `${year}\n${s1}`);
    });

    it('shows a dash for a row with no stored reason', () => {
        unmatchedPayload = payload({ movies: [A_MOVIE] });
        render(<UnmatchedAssetsPage />);
        expect(whyCell('Blade Runner 2049')).toHaveTextContent(/^—$/);
    });
});

describe('Unmatched tab — per-target ignore', () => {
    it('opens a picker listing every target on a multi-target row', async () => {
        const user = userEvent.setup();
        unmatchedPayload = payload({ series: [A_SERIES] });
        render(<UnmatchedAssetsPage />);

        await user.click(ignoreButtonsIn()[0]);

        const dialog = screen.getByRole('dialog');
        expect(
            within(dialog).getByRole('button', { name: /Everything \(3\)/ })
        ).toBeInTheDocument();
        expect(within(dialog).getByRole('button', { name: /Show poster/ })).toBeInTheDocument();
        expect(within(dialog).getByRole('button', { name: /S01/ })).toBeInTheDocument();
        expect(within(dialog).getByRole('button', { name: /S02/ })).toBeInTheDocument();
        // Opening the picker must not have ignored anything yet.
        expect(mockPostersAPI.setMatchIgnored).not.toHaveBeenCalled();
    });

    it('ignores only the chosen season, not the whole show', async () => {
        const user = userEvent.setup();
        unmatchedPayload = payload({ series: [A_SERIES] });
        render(<UnmatchedAssetsPage />);

        await user.click(ignoreButtonsIn()[0]);
        await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: /S02/ }));

        expect(mockPostersAPI.setMatchIgnored).toHaveBeenCalledTimes(1);
        expect(mockPostersAPI.setMatchIgnored).toHaveBeenCalledWith(22, {
            kind: 'media',
            ignored: true,
        });
    });

    it('fans "Everything" out over every target — one call per media_cache row', async () => {
        const user = userEvent.setup();
        unmatchedPayload = payload({ series: [A_SERIES] });
        render(<UnmatchedAssetsPage />);

        await user.click(ignoreButtonsIn()[0]);
        await user.click(
            within(screen.getByRole('dialog')).getByRole('button', { name: /Everything/ })
        );

        expect(sortedIgnoreCalls()).toEqual([
            [20, { kind: 'media', ignored: true }],
            [21, { kind: 'media', ignored: true }],
            [22, { kind: 'media', ignored: true }],
        ]);
    });

    it('still refreshes when one call in the fan-out fails', async () => {
        const user = userEvent.setup();
        // Partial success already mutated the server; the table must not keep
        // rendering rows that are now ignored.
        mockPostersAPI.setMatchIgnored
            .mockResolvedValueOnce({})
            .mockRejectedValueOnce(new Error('boom'))
            .mockResolvedValueOnce({});
        unmatchedPayload = payload({ series: [A_SERIES] });
        render(<UnmatchedAssetsPage />);

        await user.click(ignoreButtonsIn()[0]);
        await user.click(
            within(screen.getByRole('dialog')).getByRole('button', { name: /Everything/ })
        );

        expect(refresh).toHaveBeenCalled();
        expect(toast.error).toHaveBeenCalledWith(expect.stringContaining('2 of 3'));
    });
});

describe('Ignored tab — grouped rows', () => {
    /** What the backend now sends: one entry per show, carrying a target per
     *  media_cache row it covers. */
    const IGNORED_SERIES = {
        id: 20,
        title: 'Foundation',
        year: 2021,
        type: 'series',
        asset_type: 'series',
        instance_name: 'sonarr',
        missing_main_poster: true,
        missing_seasons: [1, 2],
        targets: [
            { id: 20, season_number: null },
            { id: 21, season_number: 1 },
            { id: 22, season_number: 2 },
        ],
    };

    const openIgnoredTab = async user => {
        await user.click(screen.getByRole('radio', { name: /^Ignored/ }));
    };

    it('shows one row with a chip per ignored season', async () => {
        const user = userEvent.setup();
        unmatchedPayload = { ...payload({}), ignored: [IGNORED_SERIES] };
        render(<UnmatchedAssetsPage />);
        await openIgnoredTab(user);

        expect(screen.getAllByText('Foundation')).toHaveLength(1);
        // Without these the grouped row is indistinguishable from any other.
        expect(screen.getByText('Poster')).toBeInTheDocument();
        expect(screen.getByText('S01')).toBeInTheDocument();
        expect(screen.getByText('S02')).toBeInTheDocument();
    });

    it('chips a single-season group too, so it cannot read as the whole show', async () => {
        const user = userEvent.setup();
        // Ignoring only S01 leaves one target. Without a chip this row is
        // indistinguishable from having ignored the entire show.
        unmatchedPayload = {
            ...payload({}),
            ignored: [
                {
                    ...IGNORED_SERIES,
                    id: 21,
                    missing_main_poster: false,
                    missing_seasons: [1],
                    targets: [{ id: 21, season_number: 1 }],
                },
            ],
        };
        render(<UnmatchedAssetsPage />);
        await openIgnoredTab(user);

        expect(screen.getByText('Foundation')).toBeInTheDocument();
        expect(screen.getByText('S01')).toBeInTheDocument();
        expect(screen.queryByText('Poster')).not.toBeInTheDocument();
    });

    it('does not chip a movie row, which is not a group', async () => {
        const user = userEvent.setup();
        unmatchedPayload = {
            ...payload({}),
            ignored: [{ id: 5, title: 'Blade Runner 2049', year: 2017, type: 'movie' }],
        };
        render(<UnmatchedAssetsPage />);
        await openIgnoredTab(user);

        expect(screen.getByText('Blade Runner 2049')).toBeInTheDocument();
        // MissingPosterChips falls back to a bare "Poster" chip for non-series;
        // movies carry no targets so they must not reach it at all.
        expect(screen.queryByText('Poster')).not.toBeInTheDocument();
    });

    it('restores every row the group covers, not just the first', async () => {
        const user = userEvent.setup();
        unmatchedPayload = { ...payload({}), ignored: [IGNORED_SERIES] };
        render(<UnmatchedAssetsPage />);
        await openIgnoredTab(user);

        await user.click(screen.getByRole('button', { name: 'Restore' }));

        // Whole calls, not just the ids: asserting the payload for one target
        // would let a wrong `ignored` value on the other two slip through.
        expect(sortedIgnoreCalls()).toEqual([
            [20, { kind: 'media', ignored: false }],
            [21, { kind: 'media', ignored: false }],
            [22, { kind: 'media', ignored: false }],
        ]);
    });
});

describe('Unmatched tab — poster picker targets', () => {
    it('fetches candidates for the selected season, not just the show row', async () => {
        const user = userEvent.setup();
        unmatchedPayload = payload({ series: [A_SERIES] });
        render(<UnmatchedAssetsPage />);

        await user.click(screen.getAllByRole('button', { name: 'Match' })[0]);

        // Opens on the show's own row (season_number null sorts first).
        expect(mockPostersAPI.fetchMatchCandidates).toHaveBeenLastCalledWith(20, { kind: 'media' });

        const dialog = screen.getByRole('dialog');
        await user.click(within(dialog).getByRole('button', { name: 'S02' }));

        // Candidates are season-filtered server-side, so each target needs its
        // own fetch or that season can never be matched.
        expect(mockPostersAPI.fetchMatchCandidates).toHaveBeenLastCalledWith(22, { kind: 'media' });
    });

    it('reports a failed candidate request as a failure, not an empty cache', async () => {
        const user = userEvent.setup();
        mockPostersAPI.fetchMatchCandidates.mockRejectedValue(new Error('502'));
        unmatchedPayload = payload({ movies: [A_MOVIE] });
        render(<UnmatchedAssetsPage />);

        await user.click(screen.getAllByRole('button', { name: 'Match' })[0]);

        expect(await screen.findByText(/the request failed/i)).toBeInTheDocument();
        expect(
            screen.queryByText(/No candidate posters found in your cache/i)
        ).not.toBeInTheDocument();
    });
});

describe('UnmatchedAssetsPage — where the results come from', () => {
    beforeEach(() => {
        unmatchedPayload = null;
        runStatesPayload = null;
        detailsError = null;
        runStatesError = null;
    });

    it('does not ask for a run when the run status could not be loaded', () => {
        runStatesError = new Error('500');

        render(<UnmatchedAssetsPage />);

        expect(screen.getByText(/run status could not be loaded/)).toBeInTheDocument();
        expect(screen.queryByText(/run Poster Renamerr to match/)).toBeNull();
    });

    it('says the list is Poster Renamerr’s last match, and when that ran', () => {
        unmatchedPayload = payload({ movies: [A_MOVIE] });
        const twoHoursAgo = new Date(Date.now() - 2 * 60 * 60 * 1000).toISOString();
        runStatesPayload = { poster_renamerr: { last_run: twoHoursAgo } };

        render(<UnmatchedAssetsPage />);

        expect(screen.getByText(/Based on Poster Renamerr’s last match, .+/)).toBeInTheDocument();
    });

    it('points at Poster Renamerr when there is no match data yet', () => {
        render(<UnmatchedAssetsPage />);

        expect(screen.getByText(/run Poster Renamerr to match your assets/)).toBeInTheDocument();
    });

    it('says a finished run found no media instead of asking for another run', () => {
        const twoHoursAgo = new Date(Date.now() - 2 * 60 * 60 * 1000).toISOString();
        runStatesPayload = { poster_renamerr: { last_run: twoHoursAgo, status: 'success' } };

        render(<UnmatchedAssetsPage />);

        expect(screen.getByText(/last ran .+ and found no media to check/)).toBeInTheDocument();
        expect(screen.queryByText(/run Poster Renamerr to match/)).toBeNull();
    });

    it('says the list failed to load rather than that the run found nothing', () => {
        detailsError = new Error('500');
        const twoHoursAgo = new Date(Date.now() - 2 * 60 * 60 * 1000).toISOString();
        runStatesPayload = { poster_renamerr: { last_run: twoHoursAgo, status: 'success' } };

        render(<UnmatchedAssetsPage />);

        expect(screen.getByText(/Could not load the unmatched list/)).toBeInTheDocument();
        expect(screen.queryByText(/found no media/)).toBeNull();
    });

    it('names no run when none is recorded', () => {
        unmatchedPayload = payload({ movies: [A_MOVIE] });

        render(<UnmatchedAssetsPage />);

        expect(screen.queryByText(/Based on Poster Renamer/)).toBeNull();
    });

    it('says Poster Renamerr is still running rather than that it found nothing', () => {
        runStatesPayload = {
            poster_renamerr: { last_run: new Date().toISOString(), status: 'running' },
        };

        render(<UnmatchedAssetsPage />);

        expect(
            screen.getByText(/Poster Renamerr is running; reload this page/)
        ).toBeInTheDocument();
        expect(screen.queryByText(/found no media/)).toBeNull();
    });
});

/** Andor: missing S02 only. */
const A_SEASON = {
    title: 'Andor',
    year: 2022,
    instance_name: 'sonarr',
    asset_type: 'series',
    tvdb_id: 393189,
    missing_main_poster: false,
    missing_seasons: [2],
    targets: [{ id: 30, season_number: 2 }],
};

/** The titles in the unmatched table, top to bottom. */
const titlesInOrder = () =>
    [...screen.getByText(A_MOVIE.title).closest('tbody').rows].map(
        row => [A_MOVIE, A_SERIES, A_SEASON].find(item => within(row).queryByText(item.title)).title
    );
const sortBy = column => userEvent.click(screen.getByRole('button', { name: `Sort by ${column}` }));

describe('Unmatched tab — sorting', () => {
    beforeEach(() => {
        unmatchedPayload = payload({ movies: [A_MOVIE], series: [A_SERIES, A_SEASON] });
    });

    it('sorts by Missing with a film, which has no count, last in both directions', async () => {
        render(<UnmatchedAssetsPage />);
        expect(titlesInOrder()).toEqual(['Blade Runner 2049', 'Foundation', 'Andor']);

        await sortBy('Missing');
        expect(titlesInOrder()).toEqual(['Andor', 'Foundation', 'Blade Runner 2049']);
        await sortBy('Missing');
        expect(titlesInOrder()).toEqual(['Foundation', 'Andor', 'Blade Runner 2049']);
    });

    it('sorts by Title, reverses on a second click and marks the header clicked', async () => {
        render(<UnmatchedAssetsPage />);

        await sortBy('Title');
        expect(titlesInOrder()).toEqual(['Andor', 'Blade Runner 2049', 'Foundation']);
        expect(screen.getByRole('button', { name: 'Sort by Title' })).toHaveTextContent('Title▲');
        await sortBy('Title');
        expect(titlesInOrder()).toEqual(['Foundation', 'Blade Runner 2049', 'Andor']);
        expect(screen.getByRole('button', { name: 'Sort by Title' })).toHaveTextContent('Title▼');
    });
});
