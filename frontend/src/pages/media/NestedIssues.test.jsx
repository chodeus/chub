/** The Nestarr section through the real nestarrAPI and apiCore: only fetch is faked. */
import { render, screen, fireEvent, waitFor, within, act } from '@testing-library/react';
import { ToastProvider } from '../../contexts/ToastContext.jsx';
import { UIStateProvider } from '../../contexts/UIStateContext.jsx';
import { NestedIssues } from './NestedIssues.jsx';

const nested = {
    id: 'movie_in_movie_radarr_7_abcdef0123',
    type: 'movie_in_movie',
    instance: 'radarr',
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

/** Every piece of text on the card that shows `text`, in reading order. */
const cardTexts = text =>
    [...screen.getByText(text).closest('section').querySelectorAll('*')]
        .filter(el => el.children.length === 0)
        .map(el => el.textContent);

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

    it('shows a film Plex left unmatched with its library, file and where to match it', async () => {
        await mount([FILM]);

        expect(cardTexts('Masters of the Universe')).toEqual([
            'Unmatched in Plex',
            'plex_main',
            'Films',
            'travel_explore',
            'Match',
            'Masters of the Universe',
            '2026',
            FILM_PATH,
            'Plex found no match. Match searches Plex by the id in this path, or by title if that finds nothing.',
        ]);
        expect(screen.queryByRole('button', { name: 'Fix' })).not.toBeInTheDocument();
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

        expect(cardTexts('Excision & Dion Timmer')).toEqual([
            'Unmatched in Plex',
            'plex_main',
            'Music',
            'Excision & Dion Timmer',
            '/data/music/Excision',
            'Plex found no artist of this name: check the album artist tag on the files in this folder, or choose Match… from its ⋯ menu in Plex.',
        ]);
        expect(screen.queryByRole('button', { name: /Fix|Match|Refresh/ })).not.toBeInTheDocument();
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
        expect(screen.queryByText('Unmatched in Plex')).not.toBeInTheDocument();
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

    it('keeps the card and the dialog when Plex does not show the match', async () => {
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
        expect(screen.getByText('Unmatched in Plex')).toBeInTheDocument();
    });

    it.each([
        [
            'on opening Match',
            CANDIDATES,
            refused(409, 'PLEX_ALREADY_MATCHED', 'Plex has already matched this item'),
        ],
        ['on Confirm Match', MATCH, refused(404, 'PLEX_ITEM_GONE', 'Plex no longer has this item')],
    ])('drops a card Plex no longer agrees with, %s', async (_when, route, answer) => {
        if (route === MATCH) reply(CANDIDATES, candidates([MOTU], 'tmdb-454639'));
        reply(route, answer);
        await mount([FILM]);
        fireEvent.click(screen.getByRole('button', { name: 'Match' }));
        if (route === MATCH) {
            fireEvent.click(await screen.findByRole('button', { name: 'Confirm Match' }));
        }

        expect(await screen.findByText((await answer.json()).message)).toBeInTheDocument();
        await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
        expect(screen.queryByText('Unmatched in Plex')).not.toBeInTheDocument();
    });

    it('keeps the card and says why when the match search fails', async () => {
        reply(CANDIDATES, refused(502, 'CONNECTION_FAILED', "Cannot connect to Plex 'plex_main'"));
        await mount([FILM]);
        fireEvent.click(screen.getByRole('button', { name: 'Match' }));

        expect(
            await screen.findByText(
                "Failed to load Plex's matches: Cannot connect to Plex 'plex_main'"
            )
        ).toBeInTheDocument();
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
        expect(screen.getByText('Unmatched in Plex')).toBeInTheDocument();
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

        expect(cardTexts('VA')).toEqual([
            'Match Incomplete in Plex',
            'plex_main',
            'Music',
            'refresh',
            'Refresh',
            'VA',
            '/data/music/Various Artists',
            'Plex holds this artist under its MusicBrainz id only, and lists it as unmatched. Refresh asks Plex to complete the match.',
        ]);
        expect(screen.queryByRole('button', { name: 'Match' })).not.toBeInTheDocument();
    });

    it.each([
        [
            'drops the card once Plex completes the match',
            json(200, {
                success: true,
                message: "Plex now holds 'VA' under a Plex id",
                data: { plex_id: '9', resolved: true },
            }),
            false,
        ],
        [
            'keeps the card when Plex still holds the MusicBrainz id only',
            json(200, {
                success: true,
                message: "Plex refreshed 'VA' and still holds it under its MusicBrainz id only",
                data: { plex_id: '9', resolved: false },
            }),
            true,
        ],
        [
            'drops a card Plex has matched meanwhile',
            refused(409, 'PLEX_ALREADY_MATCHED', 'Plex has already matched this item'),
            false,
        ],
        [
            'keeps the card when the refresh fails',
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
                    message: "Plex refreshed 'VA' and still holds it under its MusicBrainz id only",
                    data: { plex_id: '9', resolved: false },
                })
            );
        });
        await screen.findByText(/still holds it under its MusicBrainz id only/);
        expect(scan).toBeEnabled();
        expect(scan).toHaveAttribute('title', expect.stringMatching(/^Compare ARR media/));
    });
});
