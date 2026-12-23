/** The Nestarr section through the real nestarrAPI and apiCore: only fetch is faked. */
import { render, screen, fireEvent, waitFor, within, act } from '@testing-library/react';
import { ToastProvider } from '../../contexts/ToastContext.jsx';
import { UIStateProvider } from '../../contexts/UIStateContext.jsx';
import { NestedIssues } from './NestedIssues.jsx';

const nested = {
    id: 'movie_in_movie_radarr_7_abcdef0123',
    type: 'movie_in_movie',
    name: 'Child',
    root_folder: '/films',
    instance: 'radarr',
    instance_type: 'radarr',
    suggested_action: 'move',
    suggested_path: '/films/Child (2001)',
    path: '/films/Parent (1999)/Child (2001)',
    nested: {
        title: 'Child',
        year: 2001,
        instance: 'radarr',
        instance_type: 'radarr',
        media_id: 7,
    },
    parent: { title: 'Parent', year: 1999 },
};

const json = (status, body) => ({
    ok: status >= 200 && status < 300,
    status,
    statusText: String(status),
    headers: { get: () => 'application/json' },
    json: async () => body,
});

// Each route answers its queued replies in order; one queued with no response waits for the returned resolver.
let queues;
let calls;
const reply = (key, response) => {
    let resolve;
    const promise = response ? Promise.resolve(response) : new Promise(r => (resolve = r));
    (queues[key] ||= []).push(promise);
    return resolve;
};

beforeEach(() => {
    queues = {};
    calls = [];
    vi.stubGlobal(
        'fetch',
        vi.fn((url, init) => {
            const key = `${init.method} ${url}`;
            calls.push({ key, init });
            const next = queues[key]?.shift();
            if (!next) return Promise.reject(new TypeError(`no route ${key}`));
            return new Promise((resolve, reject) => {
                init.signal?.addEventListener('abort', () =>
                    reject(new DOMException('aborted', 'AbortError'))
                );
                next.then(resolve);
            });
        })
    );
});
afterEach(() => {
    vi.unstubAllGlobals();
});

const mount = async issues => {
    reply(
        'GET /api/nestarr/results',
        json(200, {
            success: true,
            data: { issues, warnings: [], scanned_at: '2026-12-01T00:00:00Z' },
        })
    );
    render(
        <UIStateProvider>
            <ToastProvider>
                <NestedIssues />
            </ToastProvider>
        </UIStateProvider>
    );
    await screen.findByText(`(${issues.length} issue${issues.length === 1 ? '' : 's'})`);
};

const preview = data =>
    json(200, {
        success: true,
        data: { title: 'Child', rename_preview: [], already_correct: false, ...data },
    });

const plexUnmatched = extra => ({
    type: 'unmatched_in_plex',
    instance: 'plex_main',
    instance_type: 'plex',
    parent: null,
    nested: null,
    suggested_path: null,
    suggested_action: 'review',
    ...extra,
});
const FILM_PATH =
    '/data/media/films/Masters of the Universe (2026) {tmdb-454639}/Masters of the Universe (2026) {tmdb-454639}.mkv';

/** Every piece of text in the table that shows `text`, in reading order. */
const tableTexts = text => {
    const table = screen.getByText(text).closest('section');
    const walker = document.createTreeWalker(table, NodeFilter.SHOW_TEXT);
    const texts = [];
    while (walker.nextNode()) texts.push(walker.currentNode.textContent);
    return texts.filter(part => part.trim());
};

/** The names in the table titled `title`, top to bottom. */
const namesIn = title =>
    within(screen.getByText(title).closest('section'))
        .getAllByRole('row')
        .slice(1)
        .map(row => row.cells[0].querySelector('span').textContent);

/** Each table's title and count, in page order. */
const tables = () =>
    screen.getAllByRole('heading', { level: 3 }).map(heading => {
        const [, title, count] = [...heading.querySelectorAll('span')].map(el => el.textContent);
        return `${title} (${count})`;
    });

const PLEX_VIDEO = 'Unmatched in Plex: films and shows';
const PLEX_ARTIST = 'Unmatched in Plex: artists';
const NESTED_HINT =
    "Sits inside another title's folder. Fix moves it out so the *arr can detect it.";
const ARTIST_HINT =
    'Plex found no artist of the name shown: check the album artist tag on the files in its folder, or choose Match… from its ⋯ menu in Plex.';
const artist = n =>
    plexUnmatched({
        id: `plex_nomatch_plex_main_${n}`,
        name: `Artist ${n}`,
        year: null,
        path: `/data/music/Artist ${n}`,
        library_name: 'Music',
        media_type: 'artist',
        plex_id: String(n),
    });
// As Nestarr's file check sends them: the item is its own `parent`
const fileIssue = extra => ({
    name: 'The International',
    year: 2009,
    path: '/data/media/films/The International (2009)',
    root_folder: '/data/media/films',
    instance: 'radarr',
    instance_type: 'radarr',
    parent: { title: 'The International', year: 2009 },
    nested: null,
    suggested_path: null,
    suggested_action: 'review',
    ...extra,
});
const review = extra => ({
    instance_type: 'radarr',
    parent: null,
    nested: null,
    suggested_path: null,
    suggested_action: 'review',
    ...extra,
});

const FILM = plexUnmatched({
    id: 'plex_nomatch_plex_main_301',
    name: 'Masters of the Universe',
    year: 2026,
    path: FILM_PATH,
    library_name: 'Films',
    media_type: 'movie',
    plex_id: '301',
});
const VA = plexUnmatched({
    id: 'plex_incomplete_plex_main_9',
    type: 'plex_match_incomplete',
    name: 'VA',
    year: null,
    path: '/data/music/Various Artists',
    library_name: 'Music',
    media_type: 'artist',
    plex_id: '9',
});
const MOTU_GUID = 'plex://movie/5d776d1bad5437001f7cd684';
const MOTU = { guid: MOTU_GUID, name: 'Masters of the Universe', year: '2026', score: null };

const CANDIDATES = 'POST /api/nestarr/plex-match/candidates';
const MATCH = 'POST /api/nestarr/plex-match';
const REFRESH = 'POST /api/nestarr/plex-refresh';
const candidates = (list, query = null) =>
    json(200, {
        success: true,
        message: 'Plex match candidates loaded',
        data: { title: 'Masters of the Universe', year: 2026, query, candidates: list },
    });
const refused = (status, error_code, message) =>
    json(status, { success: false, message, error_code });
const bodyOf = key => JSON.parse(calls.find(c => c.key === key).init.body);

const STILL_MBID =
    "Plex still holds 'VA' under its MusicBrainz id only, 15 s after the refresh. Scan again later to check.";

const openMatch = async () => {
    fireEvent.click(screen.getByRole('button', { name: 'Match' }));
    return screen.findByRole('dialog');
};

const openDialog = async () => {
    fireEvent.click(screen.getByRole('button', { name: 'Fix' }));
    return screen.findByRole('dialog');
};

describe('NestedIssues through the real API client', () => {
    it('keeps the dialog after an uncertain move; a second Confirm reaches the same end state', async () => {
        reply('POST /api/nestarr/preview', preview({}));
        reply(
            'POST /api/nestarr/fix',
            json(502, {
                success: false,
                message: 'ARR API returned no response — the move may not have succeeded',
                error_code: 'MOVE_UNCERTAIN',
            })
        );
        reply(
            'POST /api/nestarr/fix',
            json(200, {
                success: true,
                message: 'Media is already at the target path — no move needed',
            })
        );
        await mount([nested]);
        const dialog = await openDialog();
        fireEvent.click(await within(dialog).findByRole('button', { name: 'Confirm Move' }));

        expect(await screen.findByText(/the move may not have succeeded/)).toBeInTheDocument();
        expect(screen.getByRole('dialog')).toBe(dialog);
        expect(screen.getByText('Nested Folder')).toBeInTheDocument();

        fireEvent.click(within(dialog).getByRole('button', { name: 'Confirm Move' }));
        await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
        expect(screen.queryByText('Nested Folder')).not.toBeInTheDocument();
        expect(calls.filter(c => c.key === 'POST /api/nestarr/fix')).toHaveLength(2);
    });

    it('aborts the preview request on close, with no error toast', async () => {
        reply('POST /api/nestarr/preview');
        await mount([nested]);
        const dialog = await openDialog();
        await waitFor(() =>
            expect(calls.some(c => c.key === 'POST /api/nestarr/preview')).toBe(true)
        );
        fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));

        await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
        expect(calls.find(c => c.key === 'POST /api/nestarr/preview').init.signal.aborted).toBe(
            true
        );
        expect(screen.queryByText(/Failed to load preview/)).not.toBeInTheDocument();
    });

    it('aborts the results read when the section unmounts before it answers', async () => {
        reply('GET /api/nestarr/results');
        const { unmount } = render(
            <UIStateProvider>
                <ToastProvider>
                    <NestedIssues />
                </ToastProvider>
            </UIStateProvider>
        );
        await waitFor(() =>
            expect(calls.some(c => c.key === 'GET /api/nestarr/results')).toBe(true)
        );
        unmount();

        expect(calls.find(c => c.key === 'GET /api/nestarr/results').init.signal.aborted).toBe(
            true
        );
    });

    it('names what the server refused when the preview fails', async () => {
        reply(
            'POST /api/nestarr/preview',
            json(404, {
                success: false,
                message: "Instance 'radarr' not found in radarr config",
                error_code: 'INSTANCE_NOT_FOUND',
            })
        );
        await mount([nested]);
        fireEvent.click(screen.getByRole('button', { name: 'Fix' }));

        await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
        expect(
            screen.getByText(/Failed to load preview: Instance 'radarr' not found/)
        ).toBeInTheDocument();
    });

    it('offers no Fix while a scan runs, so a move cannot be undone by its answer', async () => {
        const answerScan = reply('POST /api/nestarr/scan');
        await mount([nested]);
        fireEvent.click(screen.getByRole('button', { name: /scan/i }));
        await screen.findByText('Scanning...');

        expect(screen.getByRole('button', { name: 'Fix' })).toBeDisabled();

        await act(async () => {
            answerScan(json(200, { success: true, data: { issues: [nested], warnings: [] } }));
        });
        await screen.findByText('Nested media scan complete');
        expect(screen.getByRole('button', { name: 'Fix' })).toBeEnabled();
    });

    it('offers no Confirm Move for an item already at its path', async () => {
        reply('POST /api/nestarr/preview', preview({ already_correct: true }));
        await mount([nested]);
        const dialog = await openDialog();

        expect(
            await within(dialog).findByText(
                'This item is already at the correct path — no action needed.'
            )
        ).toBeInTheDocument();
        expect(
            within(dialog).queryByRole('button', { name: 'Confirm Move' })
        ).not.toBeInTheDocument();
    });

    it('reads a year of 0 (the *arr knows none) without a stray 0', async () => {
        reply('POST /api/nestarr/preview', preview({ year: 0 }));
        await mount([{ ...nested, nested: { ...nested.nested, year: 0 } }]);

        expect(screen.getByText('Child').parentElement).toHaveTextContent(/^Child$/);
        const dialog = await openDialog();
        await within(dialog).findByRole('button', { name: 'Confirm Move' });
        expect(within(dialog).getByText(/out of/)).toHaveTextContent(
            "Move Child out of Parent's folder?"
        );
    });

    it('lists the tables in one fixed order, the ones that have a button first', async () => {
        const stray = review({
            id: 'stray_folder_radarr_1',
            type: 'stray_folder',
            name: 'Old Rips',
            path: '/films/Old Rips',
            root_folder: '/films',
            instance: 'radarr',
        });
        const unlisted = review({
            id: 'season_gap_sonarr_3',
            type: 'season_gap',
            name: 'Some Show',
            path: '/tv/Some Show (2020)',
            instance: 'sonarr',
        });
        await mount([unlisted, stray, artist(1), nested, VA, FILM, artist(2)]);

        expect(tables()).toEqual([
            `${PLEX_VIDEO} (1)`,
            'Match Incomplete in Plex (1)',
            'Nested Folder (1)',
            `${PLEX_ARTIST} (2)`,
            'Stray Folder (1)',
            'Season Gap (1)',
        ]);
        expect(screen.getAllByText(ARTIST_HINT)).toHaveLength(1);
    });

    it.each([
        [10, true],
        [11, false],
    ])('a table with no button and %i rows starts open: %s', async (count, open) => {
        await mount(Array.from({ length: count }, (_, i) => artist(i + 1)));
        const header = screen.getByRole('button', { name: `${PLEX_ARTIST} ${count}` });

        // A closed table keeps its rows in the page, hidden: count the rows a user is shown
        const shown = () => screen.queryAllByRole('row').length;
        const all = count + 1;
        expect(header).toHaveAttribute('aria-expanded', String(open));
        expect(shown()).toBe(open ? all : 0);
        expect(screen.getByText(ARTIST_HINT)).toBeVisible();

        fireEvent.click(header);
        expect(header).toHaveAttribute('aria-expanded', String(!open));
        expect(shown()).toBe(open ? 0 : all);
    });

    it('a table that has a button starts open however long it is', async () => {
        await mount(
            Array.from({ length: 11 }, (_, i) => ({
                ...FILM,
                id: `plex_nomatch_plex_main_${i}`,
                plex_id: String(i),
            }))
        );

        expect(screen.getAllByRole('button', { name: 'Match' })).toHaveLength(11);
    });

    it('shows a nested title with the folder it sits in and a Fix', async () => {
        await mount([nested]);

        expect(tableTexts('Child')).toEqual([
            'chevron_right',
            'Nested Folder',
            '1',
            NESTED_HINT,
            'Name',
            'Instance',
            'Path',
            'Action',
            'Child',
            '2001',
            'Inside Parent (1999)',
            'radarr',
            '/films/Parent (1999)/Child (2001)',
            'drive_file_move',
            'Fix',
        ]);
    });

    it('lists a nesting with no folder to move it to under its type, with no Fix', async () => {
        await mount([
            {
                ...nested,
                root_folder: '',
                suggested_action: 'review',
                suggested_path: null,
                parent: { ...nested.parent, year: 0 },
            },
        ]);

        expect(tableTexts('Child')).toEqual([
            'chevron_right',
            'Movie In Movie',
            '1',
            "Sits inside another title's folder: move it out so the *arr can detect it.",
            'Name',
            'Instance',
            'Path',
            'Child',
            '2001',
            'Inside Parent',
            'radarr',
            '/films/Parent (1999)/Child (2001)',
        ]);
    });

    it.each([
        [
            'the video files the *arr has no record of',
            { id: 'extra_video_radarr_5', type: 'extra_video_in_folder' },
            { video_files: ['The International.mkv', 'Sample.mkv'] },
            'Extra Video Files',
            'Not recorded by radarr: The International.mkv · Sample.mkv',
        ],
        [
            'the recorded files that are not on disk',
            { id: 'missing_file_radarr_5', type: 'missing_file' },
            { missing_files: ['The International.mkv'] },
            'Missing Files',
            'Recorded but not on disk: The International.mkv',
        ],
    ])('names %s under the folder path', async (_what, ids, files, title, detail) => {
        await mount([fileIssue({ ...ids, ...files })]);

        expect(tableTexts('The International')).toEqual([
            'chevron_right',
            title,
            '1',
            'Name',
            'Instance',
            'Path',
            'The International',
            '2009',
            'radarr',
            '/data/media/films/The International (2009)',
            detail,
        ]);
    });

    it('lists a type this page does not know under its own name, with no claim about it', async () => {
        await mount([
            review({
                id: 'season_gap_sonarr_3',
                type: 'season_gap',
                name: 'Some Show',
                year: 2020,
                path: '/tv/Some Show (2020)',
                instance: 'sonarr',
                instance_type: 'sonarr',
            }),
        ]);

        expect(tableTexts('Some Show')).toEqual([
            'chevron_right',
            'Season Gap',
            '1',
            'Name',
            'Instance',
            'Path',
            'Some Show',
            '2020',
            'sonarr',
            '/tv/Some Show (2020)',
        ]);
    });

    it('shows the Library column only in a table whose rows have a library', async () => {
        await mount([
            review({
                id: 'arr_unmatched_radarr_4',
                type: 'arr_not_in_plex',
                name: 'Only In Radarr',
                year: 2011,
                path: '/films/Only In Radarr (2011)',
                instance: 'radarr',
            }),
            review({
                id: 'plex_unmatched_plex_main_8',
                type: 'plex_not_in_arr',
                name: 'Only In Plex',
                year: 1999,
                path: null,
                instance: 'plex_main',
                instance_type: 'plex',
                library_name: 'Films',
            }),
        ]);

        expect(tableTexts('Only In Radarr').slice(1, 6)).toEqual([
            'Not in Plex',
            '1',
            'Name',
            'Instance',
            'Path',
        ]);
        expect(tableTexts('Only In Plex')).toEqual([
            'chevron_right',
            'Not in ARR',
            '1',
            'Name',
            'Instance',
            'Library',
            'Path',
            'Only In Plex',
            '1999',
            'plex_main',
            'Films',
        ]);
    });

    // jsdom lays nothing out: this reads the width a table asks for, not where the table lands
    it.each([
        ['no Library or Action column', 80, 'Stray Folder', 63.6],
        ['a Library column', 58, PLEX_ARTIST, 63.7],
        ['a Library and an Action column', 36, 'Match Incomplete in Plex', 63.8],
    ])(
        'a table with %s asks for the width that shows a path of %i characters whole',
        async (_columns, length, title, width) => {
            const row = {
                'Stray Folder': review({
                    id: 'stray_folder_radarr_1',
                    type: 'stray_folder',
                    name: 'Old Rips',
                    instance: 'radarr',
                }),
                [PLEX_ARTIST]: artist(1),
                'Match Incomplete in Plex': VA,
            }[title];
            const path = `/data/${'a'.repeat(length - 6)}`;
            await mount([
                { ...row, id: 'a shorter path', path: '/data/a' },
                { ...row, path },
            ]);

            expect(path).toHaveLength(length);
            const table = screen.getByText(title).closest('section');
            expect(table.style.getPropertyValue('--whole-path')).toBe(`${width}rem`);
        }
    );

    it('a table whose rows have no path asks for the width of its other columns', async () => {
        const row = review({
            id: 'plex_not_in_arr_1',
            type: 'plex_not_in_arr',
            name: 'Only In Plex',
            instance: 'plex_main',
            instance_type: 'plex',
            library_name: 'Films',
            path: null,
        });
        await mount([row]);

        const table = screen.getByText('Not in ARR').closest('section');
        expect(table.style.getPropertyValue('--whole-path')).toBe('28.4rem');
    });

    // jsdom lays nothing out: these are the classes that decide the width, not where the table lands
    it('a table asks for the width of its longest path only while it is open', async () => {
        await mount([artist(1)]);
        const header = screen.getByRole('button', { name: `${PLEX_ARTIST} 1` });
        const table = header.closest('section');
        const wholePath = 'min-w-[min(100%,var(--whole-path))]';
        const closedHalf = '@5xl:basis-[calc(50%-0.375rem)]';
        expect(table).toHaveClass(wholePath);
        expect(table).not.toHaveClass(closedHalf);

        fireEvent.click(header);
        expect(table).toHaveClass(closedHalf);
        expect(table).not.toHaveClass(wholePath);

        fireEvent.click(header);
        expect(table).toHaveClass(wholePath);
        expect(table).not.toHaveClass(closedHalf);
    });

    it('sorts one table by the column header clicked, and reverses on a second click', async () => {
        const mixed = [
            { ...artist(2), path: '/data/music/c', instance: 'plex_c' },
            { ...artist(10), path: '/data/music/a', instance: 'plex_b' },
            { ...artist(1), path: '/data/music/b', instance: 'plex_a' },
        ];
        await mount([
            ...mixed,
            { ...VA, name: 'Zed' },
            { ...VA, id: 'plex_incomplete_plex_main_8', name: 'Abe' },
        ]);
        expect(namesIn(PLEX_ARTIST)).toEqual(['Artist 2', 'Artist 10', 'Artist 1']);
        const artists = within(screen.getByText(PLEX_ARTIST).closest('section'));

        fireEvent.click(artists.getByRole('button', { name: 'Sort by Name' }));
        expect(namesIn(PLEX_ARTIST)).toEqual(['Artist 1', 'Artist 2', 'Artist 10']);
        fireEvent.click(artists.getByRole('button', { name: 'Sort by Name' }));
        expect(namesIn(PLEX_ARTIST)).toEqual(['Artist 10', 'Artist 2', 'Artist 1']);

        fireEvent.click(artists.getByRole('button', { name: 'Sort by Path' }));
        expect(namesIn(PLEX_ARTIST)).toEqual(['Artist 10', 'Artist 1', 'Artist 2']);
        fireEvent.click(artists.getByRole('button', { name: 'Sort by Instance' }));
        expect(namesIn(PLEX_ARTIST)).toEqual(['Artist 1', 'Artist 10', 'Artist 2']);
        expect(artists.getByRole('button', { name: 'Sort by Instance' })).toHaveTextContent(
            'Instance▲'
        );

        expect(namesIn('Match Incomplete in Plex')).toEqual(['Zed', 'Abe']);
    });

    it('keeps a table sorted while it is closed and after a row leaves it', async () => {
        reply(
            REFRESH,
            json(200, {
                success: true,
                message: "Plex now holds 'Abe' under a Plex id",
                data: { plex_id: '8', resolved: true },
            })
        );
        await mount([
            { ...VA, name: 'Zed' },
            { ...VA, id: 'plex_incomplete_plex_main_8', plex_id: '8', name: 'Abe' },
            { ...VA, id: 'plex_incomplete_plex_main_7', plex_id: '7', name: 'Moe' },
        ]);
        const title = 'Match Incomplete in Plex';
        const table = within(screen.getByText(title).closest('section'));
        fireEvent.click(table.getByRole('button', { name: 'Sort by Name' }));
        expect(namesIn(title)).toEqual(['Abe', 'Moe', 'Zed']);

        const header = table.getByRole('button', { name: `${title} 3` });
        fireEvent.click(header);
        fireEvent.click(header);
        expect(namesIn(title)).toEqual(['Abe', 'Moe', 'Zed']);

        fireEvent.click(table.getAllByRole('button', { name: 'Refresh' })[0]);
        await screen.findByText("Plex now holds 'Abe' under a Plex id");
        expect(namesIn(title)).toEqual(['Moe', 'Zed']);
        expect(bodyOf(REFRESH)).toEqual({ instance: 'plex_main', plex_id: '8' });
    });

    it('sorts by Library with the rows that have none last in both directions', async () => {
        const row = (name, library_name) =>
            review({
                id: `plex_not_in_arr_${name}`,
                type: 'plex_not_in_arr',
                name,
                instance: 'plex_main',
                instance_type: 'plex',
                library_name,
                path: null,
            });
        await mount([row('Bee', ''), row('Ay', 'Films'), row('Dee', ''), row('Cee', 'Anime')]);
        const table = within(screen.getByText('Not in ARR').closest('section'));

        fireEvent.click(table.getByRole('button', { name: 'Sort by Library' }));
        expect(namesIn('Not in ARR')).toEqual(['Cee', 'Ay', 'Bee', 'Dee']);
        fireEvent.click(table.getByRole('button', { name: 'Sort by Library' }));
        expect(namesIn('Not in ARR')).toEqual(['Ay', 'Cee', 'Bee', 'Dee']);
    });

    // The rem numbers of wholePathWidth in IssueTables.jsx mirror these classes
    it('sets the widths of the Name, Instance, Library and Action columns on their header cells', async () => {
        await mount([VA]);

        const widths = within(screen.getByText('Match Incomplete in Plex').closest('section'))
            .getAllByRole('columnheader')
            .map(th => [
                th.textContent,
                [...th.classList].filter(name => name.startsWith('@4xl:w-')).join(' '),
            ]);
        expect(widths).toEqual([
            ['Name', '@4xl:w-[26%]'],
            ['Instance', '@4xl:w-36'],
            ['Library', '@4xl:w-40'],
            ['Path', ''],
            ['Action', '@4xl:w-40'],
        ]);
    });

    it('keeps a Refresh that waits for Plex on its own row when the table is sorted meanwhile', async () => {
        const answerRefresh = reply(REFRESH);
        await mount([
            { ...VA, id: 'plex_incomplete_plex_main_1', plex_id: '1', name: 'Zed' },
            { ...VA, id: 'plex_incomplete_plex_main_8', plex_id: '8', name: 'Abe' },
            { ...VA, id: 'plex_incomplete_plex_main_7', plex_id: '7', name: 'Moe' },
        ]);
        const title = 'Match Incomplete in Plex';
        const table = within(screen.getByText(title).closest('section'));
        fireEvent.click(table.getAllByRole('button', { name: 'Refresh' })[0]);
        await screen.findByText('Refreshing...');

        fireEvent.click(table.getByRole('button', { name: 'Sort by Name' }));
        expect(namesIn(title)).toEqual(['Abe', 'Moe', 'Zed']);
        expect(within(table.getAllByRole('row')[3]).getByText('Refreshing...')).toBeVisible();
        await act(async () => {
            answerRefresh(
                json(200, {
                    success: true,
                    message: "Plex now holds 'Zed' under a Plex id",
                    data: { plex_id: '1', resolved: true },
                })
            );
        });

        await screen.findByText("Plex now holds 'Zed' under a Plex id");
        expect(namesIn(title)).toEqual(['Abe', 'Moe']);
        expect(calls.filter(call => call.key === REFRESH)).toHaveLength(1);
        expect(bodyOf(REFRESH)).toEqual({ instance: 'plex_main', plex_id: '1' });
    });

    it('shows a film Plex left unmatched with its library, file and where to match it', async () => {
        await mount([FILM]);

        expect(tableTexts('Masters of the Universe')).toEqual([
            'chevron_right',
            PLEX_VIDEO,
            '1',
            'Plex found no match. Match searches Plex by the id in the path, or by title if that finds nothing.',
            'Name',
            'Instance',
            'Library',
            'Path',
            'Action',
            'Masters of the Universe',
            '2026',
            'plex_main',
            'Films',
            FILM_PATH,
            'travel_explore',
            'Match',
        ]);
        // A table in its wide layout cuts a long path short: the whole path is in its tooltip
        expect(screen.getByText(FILM_PATH)).toHaveAttribute('title', FILM_PATH);
        expect(screen.queryByRole('button', { name: 'Fix' })).not.toBeInTheDocument();
    });

    it('lists a show Plex left unmatched with the films, with a Match', async () => {
        const show = {
            ...FILM,
            id: 'plex_nomatch_plex_main_7',
            plex_id: '7',
            name: 'Some Show',
            media_type: 'show',
            library_name: 'TV Programmes',
        };
        await mount([show, FILM, artist(1)]);

        expect(tables()).toEqual([`${PLEX_VIDEO} (2)`, `${PLEX_ARTIST} (1)`]);
        expect(screen.getAllByRole('button', { name: 'Match' })).toHaveLength(2);
    });

    it('points an artist Plex left unmatched at the album artist tag', async () => {
        await mount([
            plexUnmatched({
                id: 'plex_nomatch_plex_main_279607',
                name: 'Excision & Dion Timmer',
                year: null,
                path: '/data/music/Excision',
                library_name: 'Music',
                media_type: 'artist',
                plex_id: '279607',
            }),
        ]);

        expect(tableTexts('Excision & Dion Timmer')).toEqual([
            'chevron_right',
            PLEX_ARTIST,
            '1',
            ARTIST_HINT,
            'Name',
            'Instance',
            'Library',
            'Path',
            'Excision & Dion Timmer',
            'plex_main',
            'Music',
            '/data/music/Excision',
        ]);
        expect(
            screen.queryByRole('button', { name: /^(Fix|Match|Refresh)$/ })
        ).not.toBeInTheDocument();
    });

    it('matches a film to the result its path id found, after a Confirm', async () => {
        reply(CANDIDATES, candidates([MOTU], 'tmdb-454639'));
        reply(
            MATCH,
            json(200, {
                success: true,
                message: "Matched 'Masters of the Universe' in Plex",
                data: { plex_id: '301', guid: MOTU_GUID },
            })
        );
        await mount([FILM]);
        const dialog = await openMatch();

        expect(
            await within(dialog).findByText(/Found in Plex by the id in the path/)
        ).toHaveTextContent('Found in Plex by the id in the path, tmdb-454639:');
        expect(
            within(dialog).getByRole('radio', { name: 'Masters of the Universe 2026' })
        ).toBeChecked();
        expect(within(dialog).getByText(FILM_PATH)).toBeInTheDocument();
        expect(calls.some(c => c.key === MATCH)).toBe(false);

        fireEvent.click(within(dialog).getByRole('button', { name: 'Confirm Match' }));

        expect(
            await screen.findByText("Matched 'Masters of the Universe' in Plex")
        ).toBeInTheDocument();
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
        expect(screen.queryByText(PLEX_VIDEO)).not.toBeInTheDocument();
        expect(bodyOf(CANDIDATES)).toEqual({ instance: 'plex_main', plex_id: '301' });
        expect(bodyOf(MATCH)).toEqual({ instance: 'plex_main', plex_id: '301', guid: MOTU_GUID });
    });

    it("makes the user pick one of Plex's closest results when no path id found a match", async () => {
        const heMan = {
            guid: 'plex://movie/he-man',
            name: 'He-Man Has the Power',
            year: null,
            score: 0,
        };
        reply(CANDIDATES, candidates([{ ...MOTU, score: 97 }, heMan]));
        reply(MATCH, json(200, { success: true, message: 'Matched', data: {} }));
        await mount([FILM]);
        const dialog = await openMatch();

        expect(
            await within(dialog).findByText(/No id in the path found a match/)
        ).toHaveTextContent(
            "No id in the path found a match. Plex's closest results for Masters of the Universe (2026):"
        );
        const first = within(dialog).getByRole('radio', {
            name: 'Masters of the Universe 2026 score 97',
        });
        const second = within(dialog).getByRole('radio', { name: 'He-Man Has the Power score 0' });
        expect([first.checked, second.checked]).toEqual([false, false]);
        expect(within(dialog).getByRole('button', { name: 'Confirm Match' })).toBeDisabled();

        fireEvent.click(second);
        fireEvent.click(within(dialog).getByRole('button', { name: 'Confirm Match' }));

        await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
        expect(bodyOf(MATCH).guid).toBe('plex://movie/he-man');
    });

    it('offers no Confirm Match when Plex finds nothing', async () => {
        reply(CANDIDATES, candidates([]));
        await mount([FILM]);
        const dialog = await openMatch();

        expect(await within(dialog).findByText(/Plex found nothing for/)).toHaveTextContent(
            'Plex found nothing for Masters of the Universe. To search with other words, choose Match… from its ⋯ menu in Plex.'
        );
        expect(
            within(dialog).queryByRole('button', { name: 'Confirm Match' })
        ).not.toBeInTheDocument();
    });

    it('keeps the row and the dialog when Plex does not show the match', async () => {
        const unconfirmed =
            "Plex took the match for 'Masters of the Universe' but still lists it as unmatched after 15 s. Scan again to check.";
        reply(CANDIDATES, candidates([MOTU], 'tmdb-454639'));
        reply(MATCH, refused(502, 'PLEX_MATCH_NOT_CONFIRMED', unconfirmed));
        await mount([FILM]);
        const dialog = await openMatch();
        fireEvent.click(await within(dialog).findByRole('button', { name: 'Confirm Match' }));

        expect(await screen.findByText(unconfirmed)).toBeInTheDocument();
        expect(screen.getByRole('dialog')).toBe(dialog);
        expect(within(dialog).getByRole('button', { name: 'Confirm Match' })).toBeEnabled();
        expect(screen.getByText(PLEX_VIDEO)).toBeInTheDocument();
    });

    it.each([
        [
            'on opening Match',
            CANDIDATES,
            refused(409, 'PLEX_ALREADY_MATCHED', 'Plex has already matched this item'),
        ],
        ['on Confirm Match', MATCH, refused(404, 'PLEX_ITEM_GONE', 'Plex no longer has this item')],
    ])('drops a row Plex no longer agrees with, %s', async (_when, route, answer) => {
        if (route === MATCH) reply(CANDIDATES, candidates([MOTU], 'tmdb-454639'));
        reply(route, answer);
        await mount([FILM]);
        fireEvent.click(screen.getByRole('button', { name: 'Match' }));
        if (route === MATCH) {
            fireEvent.click(await screen.findByRole('button', { name: 'Confirm Match' }));
        }

        expect(await screen.findByText((await answer.json()).message)).toBeInTheDocument();
        await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
        expect(screen.queryByText(PLEX_VIDEO)).not.toBeInTheDocument();
    });

    it('keeps the row and says why when the match search fails', async () => {
        reply(CANDIDATES, refused(502, 'CONNECTION_FAILED', "Cannot connect to Plex 'plex_main'"));
        await mount([FILM]);
        fireEvent.click(screen.getByRole('button', { name: 'Match' }));

        expect(
            await screen.findByText(
                "Failed to load Plex's matches: Cannot connect to Plex 'plex_main'"
            )
        ).toBeInTheDocument();
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
        expect(screen.getByText(PLEX_VIDEO)).toBeInTheDocument();
    });

    it('aborts the match search on Cancel, with no error toast', async () => {
        reply(CANDIDATES);
        await mount([FILM]);
        const dialog = await openMatch();
        await waitFor(() => expect(calls.some(c => c.key === CANDIDATES)).toBe(true));
        fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));

        await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
        expect(calls.find(c => c.key === CANDIDATES).init.signal.aborted).toBe(true);
        expect(screen.queryByText(/Failed to load/)).not.toBeInTheDocument();
    });

    it('offers no Match or Refresh while a scan runs', async () => {
        const answerScan = reply('POST /api/nestarr/scan');
        await mount([FILM, VA]);
        fireEvent.click(screen.getByRole('button', { name: /scan/i }));
        await screen.findByText('Scanning...');

        expect(screen.getByRole('button', { name: 'Match' })).toBeDisabled();
        expect(screen.getByRole('button', { name: 'Refresh' })).toBeDisabled();

        await act(async () => {
            answerScan(json(200, { success: true, data: { issues: [FILM, VA], warnings: [] } }));
        });
        await screen.findByText('Nested media scan complete');
        expect(screen.getByRole('button', { name: 'Match' })).toBeEnabled();
        expect(screen.getByRole('button', { name: 'Refresh' })).toBeEnabled();
    });

    it('shows an artist Plex holds under a MusicBrainz id with a Refresh, not as unmatched', async () => {
        await mount([VA]);

        expect(tableTexts('VA')).toEqual([
            'chevron_right',
            'Match Incomplete in Plex',
            '1',
            'Plex holds the artist under its MusicBrainz id only, and lists it as unmatched. Refresh asks Plex to complete the match.',
            'Name',
            'Instance',
            'Library',
            'Path',
            'Action',
            'VA',
            'plex_main',
            'Music',
            '/data/music/Various Artists',
            'refresh',
            'Refresh',
        ]);
        expect(screen.queryByRole('button', { name: 'Match' })).not.toBeInTheDocument();
    });

    it.each([
        [
            'drops the row once Plex completes the match',
            json(200, {
                success: true,
                message: "Plex now holds 'VA' under a Plex id",
                data: { plex_id: '9', resolved: true },
            }),
            false,
        ],
        [
            'keeps the row when Plex still holds the MusicBrainz id only',
            json(200, {
                success: true,
                message: STILL_MBID,
                data: { plex_id: '9', resolved: false },
            }),
            true,
        ],
        [
            'drops a row Plex has matched meanwhile',
            refused(409, 'PLEX_ALREADY_MATCHED', 'Plex has already matched this item'),
            false,
        ],
        [
            'keeps the row when the refresh fails',
            refused(
                502,
                'PLEX_REQUEST_FAILED',
                'Plex refresh failed: timed out — see the server log'
            ),
            true,
        ],
    ])('Refresh %s', async (_name, answer, kept) => {
        reply(REFRESH, answer);
        await mount([VA]);
        fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));

        expect(await screen.findByText((await answer.json()).message)).toBeInTheDocument();
        expect(bodyOf(REFRESH)).toEqual({ instance: 'plex_main', plex_id: '9' });
        expect(screen.queryAllByText('Match Incomplete in Plex')).toHaveLength(kept ? 1 : 0);
        if (kept) expect(screen.getByRole('button', { name: 'Refresh' })).toBeEnabled();
        expect(screen.getByRole('button', { name: /scan/i })).toBeEnabled();
    });

    it('takes the answer to a Refresh for a table closed meanwhile', async () => {
        const answerRefresh = reply(REFRESH);
        await mount([
            VA,
            { ...VA, id: 'plex_incomplete_plex_main_10', plex_id: '10', name: 'Abe' },
        ]);
        const header = screen.getByRole('button', { name: 'Match Incomplete in Plex 2' });
        fireEvent.click(screen.getAllByRole('button', { name: 'Refresh' })[0]);
        await screen.findByText('Refreshing...');

        fireEvent.click(header);
        expect(screen.queryAllByRole('row')).toHaveLength(0);
        await act(async () => {
            answerRefresh(
                json(200, {
                    success: true,
                    message: "Plex now holds 'VA' under a Plex id",
                    data: { plex_id: '9', resolved: true },
                })
            );
        });

        await screen.findByText("Plex now holds 'VA' under a Plex id");
        expect(tables()).toEqual(['Match Incomplete in Plex (1)']);
        expect(screen.getByRole('button', { name: /scan/i })).toBeEnabled();
        fireEvent.click(header);
        expect(tableTexts('Match Incomplete in Plex')).toContain('Abe');
        expect(tableTexts('Match Incomplete in Plex')).not.toContain('VA');
        expect(calls.filter(call => call.key === REFRESH)).toHaveLength(1);
    });

    it('holds Scan until Plex answers a Refresh', async () => {
        const answerRefresh = reply(REFRESH);
        await mount([VA]);
        fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
        await screen.findByText('Refreshing...');

        const scan = screen.getByRole('button', { name: /scan/i });
        expect(scan).toBeDisabled();
        expect(scan).toHaveAttribute('title', 'Wait for Plex to answer the refresh');

        await act(async () => {
            answerRefresh(
                json(200, {
                    success: true,
                    message: STILL_MBID,
                    data: { plex_id: '9', resolved: false },
                })
            );
        });
        await screen.findByText(STILL_MBID);
        expect(scan).toBeEnabled();
        expect(scan).toHaveAttribute('title', expect.stringMatching(/^Compare ARR media/));
    });
});
