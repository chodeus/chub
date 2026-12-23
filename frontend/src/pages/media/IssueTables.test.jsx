/** The issue tables of the Nestarr section: what lists where, in which order and width; only fetch is faked. */
import { screen, fireEvent, within, act } from '@testing-library/react';
import {
    fakeFetch,
    nested,
    json,
    calls,
    reply,
    mount,
    plexUnmatched,
    FILM_PATH,
    tableTexts,
    tableOf,
    namesIn,
    tables,
    PLEX_VIDEO,
    PLEX_ARTIST,
    NESTED_HINT,
    ARTIST_HINT,
    artist,
    fileIssue,
    review,
    FILM,
    VA,
    REFRESH,
    bodyOf,
} from '../../test/nestarrKit.jsx';

fakeFetch();

describe('The issue tables through the real API client', () => {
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
            const table = tableOf(title);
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

        const table = tableOf('Not in ARR');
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
        const artists = within(tableOf(PLEX_ARTIST));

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

    it('names the sorted column and its direction for a screen reader', async () => {
        await mount([artist(1), artist(2)]);
        const table = within(tableOf(PLEX_ARTIST));
        const sorted = () =>
            table.getAllByRole('columnheader').map(th => th.getAttribute('aria-sort'));
        expect(sorted()).toEqual([null, null, null, null]);

        fireEvent.click(table.getByRole('button', { name: 'Sort by Name' }));
        expect(sorted()).toEqual(['ascending', null, null, null]);
        fireEvent.click(table.getByRole('button', { name: 'Sort by Name' }));
        expect(sorted()).toEqual(['descending', null, null, null]);
        fireEvent.click(table.getByRole('button', { name: 'Sort by Path' }));
        expect(sorted()).toEqual([null, null, null, 'ascending']);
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
        const table = within(tableOf(title));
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
        const table = within(tableOf('Not in ARR'));

        fireEvent.click(table.getByRole('button', { name: 'Sort by Library' }));
        expect(namesIn('Not in ARR')).toEqual(['Cee', 'Ay', 'Bee', 'Dee']);
        fireEvent.click(table.getByRole('button', { name: 'Sort by Library' }));
        expect(namesIn('Not in ARR')).toEqual(['Ay', 'Cee', 'Bee', 'Dee']);
    });

    // The rem numbers of wholePathWidth in IssueTables.jsx mirror these classes
    it('sets the widths of the Name, Instance, Library and Action columns on their header cells', async () => {
        await mount([VA]);

        const widths = within(tableOf('Match Incomplete in Plex'))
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
        const table = within(tableOf(title));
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
});
