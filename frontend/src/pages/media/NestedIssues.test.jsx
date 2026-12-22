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
        await mount([
            plexUnmatched({
                id: 'plex_nomatch_plex_main_301',
                name: 'Masters of the Universe',
                year: 2026,
                path: FILM_PATH,
                library_name: 'Films',
                media_type: 'movie',
                plex_id: '301',
            }),
        ]);

        expect(cardTexts('Masters of the Universe')).toEqual([
            'Unmatched in Plex',
            'plex_main',
            'Films',
            'Masters of the Universe',
            '2026',
            FILM_PATH,
            'Plex found no match: choose Match… from its ⋯ menu in Plex. An id such as tmdb-12345 works as the title under Search Options.',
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
        expect(screen.queryByRole('button', { name: 'Fix' })).not.toBeInTheDocument();
    });
});
