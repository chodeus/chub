/** Test kit of the Nestarr section: it runs through the real nestarrAPI and apiCore, only fetch is faked. */
import { render, screen, fireEvent, within } from '@testing-library/react';
import { ToastProvider } from '../contexts/ToastContext.jsx';
import { UIStateProvider } from '../contexts/UIStateContext.jsx';
import { NestedIssues } from '../pages/media/NestedIssues.jsx';

export const nested = {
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

export const json = (status, body) => ({
    ok: status >= 200 && status < 300,
    status,
    statusText: String(status),
    headers: { get: () => 'application/json' },
    json: async () => body,
});

// Each route answers its queued replies in order; one queued with no response waits for the returned resolver.
let queues;
export const calls = [];
export const reply = (key, response) => {
    let resolve;
    const promise = response ? Promise.resolve(response) : new Promise(r => (resolve = r));
    (queues[key] ||= []).push(promise);
    return resolve;
};

/** Call once at the top of a test file: each of its tests then starts with no route and no call. */
export const fakeFetch = () => {
    beforeEach(() => {
        queues = {};
        calls.length = 0;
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
};

export const mount = async issues => {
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

export const preview = data =>
    json(200, {
        success: true,
        data: { title: 'Child', rename_preview: [], already_correct: false, ...data },
    });

export const plexUnmatched = extra => ({
    type: 'unmatched_in_plex',
    instance: 'plex_main',
    instance_type: 'plex',
    parent: null,
    nested: null,
    suggested_path: null,
    suggested_action: 'review',
    ...extra,
});
export const FILM_PATH =
    '/data/media/films/Masters of the Universe (2026) {tmdb-454639}/Masters of the Universe (2026) {tmdb-454639}.mkv';

/** Every piece of text in the table that shows `text`, in reading order. */
export const tableTexts = text => {
    const table = screen.getByText(text).closest('section');
    const walker = document.createTreeWalker(table, NodeFilter.SHOW_TEXT);
    const texts = [];
    while (walker.nextNode()) texts.push(walker.currentNode.textContent);
    return texts.filter(part => part.trim());
};

/** The table titled `title`; a chip above the tables can show the same text. */
export const tableOf = title => screen.getByText(title, { selector: 'h3 span' }).closest('section');

/** The names in the table titled `title`, top to bottom. */
export const namesIn = title =>
    within(tableOf(title))
        .getAllByRole('row')
        .slice(1)
        .map(row => row.cells[0].querySelector('span').textContent);

/** Each table's title and count, in page order. */
export const tables = () =>
    screen.getAllByRole('heading', { level: 3 }).map(heading => {
        const [, title, count] = [...heading.querySelectorAll('span')].map(el => el.textContent);
        return `${title} (${count})`;
    });

export const PLEX_VIDEO = 'Unmatched in Plex: films and shows';
export const PLEX_ARTIST = 'Unmatched in Plex: artists';
export const NESTED_HINT =
    "Sits inside another title's folder. Fix moves it out so the *arr can detect it.";
export const ARTIST_HINT =
    'Plex found no artist of the name shown: check the album artist tag on the files in its folder, or choose Match… from its ⋯ menu in Plex.';
export const artist = n =>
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
export const fileIssue = extra => ({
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
export const review = extra => ({
    instance_type: 'radarr',
    parent: null,
    nested: null,
    suggested_path: null,
    suggested_action: 'review',
    ...extra,
});

export const FILM = plexUnmatched({
    id: 'plex_nomatch_plex_main_301',
    name: 'Masters of the Universe',
    year: 2026,
    path: FILM_PATH,
    library_name: 'Films',
    media_type: 'movie',
    plex_id: '301',
});
export const VA = plexUnmatched({
    id: 'plex_incomplete_plex_main_9',
    type: 'plex_match_incomplete',
    name: 'VA',
    year: null,
    path: '/data/music/Various Artists',
    library_name: 'Music',
    media_type: 'artist',
    plex_id: '9',
});
export const MOTU_GUID = 'plex://movie/5d776d1bad5437001f7cd684';
export const MOTU = { guid: MOTU_GUID, name: 'Masters of the Universe', year: '2026', score: null };

export const CANDIDATES = 'POST /api/nestarr/plex-match/candidates';
export const MATCH = 'POST /api/nestarr/plex-match';
export const REFRESH = 'POST /api/nestarr/plex-refresh';
export const candidates = (list, query = null) =>
    json(200, {
        success: true,
        message: 'Plex match candidates loaded',
        data: { title: 'Masters of the Universe', year: 2026, query, candidates: list },
    });
export const refused = (status, error_code, message) =>
    json(status, { success: false, message, error_code });
export const bodyOf = key => JSON.parse(calls.find(c => c.key === key).init.body);

export const STILL_MBID =
    "Plex still holds 'VA' under its MusicBrainz id only, 15 s after the refresh. Scan again later to check.";

export const openMatch = async () => {
    fireEvent.click(screen.getByRole('button', { name: 'Match' }));
    return screen.findByRole('dialog');
};

export const openDialog = async () => {
    fireEvent.click(screen.getByRole('button', { name: 'Fix' }));
    return screen.findByRole('dialog');
};
