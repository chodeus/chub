/** "Refresh cache" reloads the duplicate list only after the refresh job ends. */
import { render as rtlRender, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { UIStateProvider } from '../../contexts/UIStateContext.jsx';
import { apiCore } from '../../utils/api/core.js';

const media = {
    fetchDuplicates: vi.fn(),
    fetchDuplicateMembers: vi.fn(),
    fetchCollections: vi.fn(),
    refreshLibrary: vi.fn(),
    fetchOrphaned: vi.fn(),
    fetchIncompleteMetadata: vi.fn(),
    resolveDuplicates: vi.fn(),
    exportMedia: vi.fn(),
};
const nestarr = {
    getResults: vi.fn(() => Promise.resolve({ data: null })),
    scan: vi.fn(),
    preview: vi.fn(),
    fix: vi.fn(),
};
const poll = { pollJobUntilDone: vi.fn(), POLL_UNREACHABLE: 'unreachable' };
const toast = { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() };

vi.mock('../../utils/api/media.js', () => ({ mediaAPI: media }));
vi.mock('../../utils/api/nestarr.js', () => ({ nestarrAPI: nestarr }));
vi.mock('../../utils/jobPoll.js', () => poll);
vi.mock('../../contexts/ToastContext.jsx', () => ({ useToast: () => toast }));

const { default: MediaManagePage } = await import('./MediaManagePage.jsx');

const render = ui => rtlRender(ui, { wrapper: UIStateProvider });

const deferred = () => {
    let resolve;
    const promise = new Promise(r => (resolve = r));
    return { promise, resolve };
};

const clickRefresh = async () => {
    render(<MediaManagePage />);
    await waitFor(() => expect(media.fetchDuplicates).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByRole('button', { name: /refresh cache/i }));
};

describe('MediaManagePage Refresh cache', () => {
    let job;
    let clearCache;

    beforeEach(() => {
        job = deferred();
        clearCache = vi.spyOn(apiCore, 'clearCache');
        media.fetchDuplicates.mockResolvedValue({ data: { duplicates: [] } });
        media.fetchCollections.mockResolvedValue({ data: { collections: [] } });
        media.refreshLibrary.mockResolvedValue({ data: { job_id: 7 } });
        poll.pollJobUntilDone.mockReturnValue(job.promise);
    });

    it('reloads the duplicate list only after the refresh job ends', async () => {
        await clickRefresh();

        await waitFor(() =>
            expect(poll.pollJobUntilDone).toHaveBeenCalledWith(7, expect.any(Object))
        );
        expect(media.fetchDuplicates).toHaveBeenCalledTimes(1);
        expect(clearCache).not.toHaveBeenCalledWith('/media');

        job.resolve('success');

        await waitFor(() => expect(media.fetchDuplicates).toHaveBeenCalledTimes(2));
        expect(clearCache).toHaveBeenCalledWith('/media');
        expect(clearCache.mock.invocationCallOrder.at(-1)).toBeLessThan(
            media.fetchDuplicates.mock.invocationCallOrder[1]
        );
        expect(toast.success).toHaveBeenCalledWith('Cache refreshed');
    });

    it('still reloads, and says so, when the refresh job fails', async () => {
        await clickRefresh();
        job.resolve('error');

        await waitFor(() => expect(media.fetchDuplicates).toHaveBeenCalledTimes(2));
        expect(toast.error).toHaveBeenCalledWith('Cache refresh ended: error');
        expect(toast.success).not.toHaveBeenCalled();
    });

    it('stays quiet when the page is left before the job ends', async () => {
        const { unmount } = render(<MediaManagePage />);
        await waitFor(() => expect(media.fetchDuplicates).toHaveBeenCalledTimes(1));
        fireEvent.click(screen.getByRole('button', { name: /refresh cache/i }));
        await waitFor(() => expect(poll.pollJobUntilDone).toHaveBeenCalled());

        unmount();
        job.resolve('success');
        await job.promise;
        await new Promise(r => setTimeout(r, 50));

        expect(poll.pollJobUntilDone.mock.calls[0][1].cancelled).toBe(true);
        expect(clearCache).not.toHaveBeenCalledWith('/media');
        expect(media.fetchDuplicates).toHaveBeenCalledTimes(1);
        expect(toast.success).not.toHaveBeenCalled();
        expect(toast.error).not.toHaveBeenCalled();
    });

    it('reloads a group’s copies after a refresh, even under the same key', async () => {
        const group = { normalized_title: 'samefilm', title: 'Same Film', count: 2, ids: '1,2' };
        media.fetchDuplicates.mockResolvedValue({ data: { duplicates: [group] } });
        media.fetchDuplicateMembers.mockResolvedValue({ data: { members: [] } });
        render(<MediaManagePage />);
        fireEvent.click(await screen.findByRole('button', { name: /Same Film/ }));
        await waitFor(() => expect(media.fetchDuplicateMembers).toHaveBeenCalledTimes(1));

        media.fetchDuplicates.mockResolvedValue({ data: { duplicates: [{ ...group }] } });
        fireEvent.click(screen.getByRole('button', { name: /refresh cache/i }));
        job.resolve('success');
        await waitFor(() => expect(media.fetchDuplicates).toHaveBeenCalledTimes(2));
        await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Cache refreshed'));
        fireEvent.click(await screen.findByRole('button', { name: /Same Film/ }));

        await waitFor(() => expect(media.fetchDuplicateMembers).toHaveBeenCalledTimes(2));
    });

    it('drops a copies request that returns after the list reloaded', async () => {
        const group = { normalized_title: 'samefilm', title: 'Same Film', count: 2, ids: '1,2' };
        media.fetchDuplicates.mockResolvedValue({ data: { duplicates: [group] } });
        let answerOld;
        media.fetchDuplicateMembers.mockReturnValueOnce(new Promise(r => (answerOld = r)));
        render(<MediaManagePage />);
        fireEvent.click(await screen.findByRole('button', { name: /Same Film/ }));

        media.fetchDuplicates.mockResolvedValue({ data: { duplicates: [{ ...group }] } });
        fireEvent.click(screen.getByRole('button', { name: /refresh cache/i }));
        job.resolve('success');
        await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Cache refreshed'));
        answerOld({ data: { members: [{ id: 1, path: '/old/copy' }] } });
        media.fetchDuplicateMembers.mockResolvedValue({ data: { members: [] } });
        fireEvent.click(await screen.findByRole('button', { name: /Same Film/ }));

        await waitFor(() => expect(media.fetchDuplicateMembers).toHaveBeenCalledTimes(2));
    });

    it('drops a copies answer that lands between the reload commit and its effects', async () => {
        const group = { normalized_title: 'samefilm', title: 'Same Film', count: 2, ids: '1,2' };
        media.fetchDuplicates.mockResolvedValue({ data: { duplicates: [group] } });
        let answerOld;
        media.fetchDuplicateMembers.mockReturnValueOnce(new Promise(r => (answerOld = r)));
        render(<MediaManagePage />);
        fireEvent.click(await screen.findByRole('button', { name: /Same Film/ }));

        media.fetchDuplicates.mockResolvedValue({ data: { duplicates: [{ ...group }] } });
        // Queued at the toast, the answer runs after React's commit task and before its passive-effect task.
        toast.success.mockImplementationOnce(() =>
            setImmediate(() =>
                answerOld({ data: { members: [{ id: 1, live: { path: '/old/copy' } }] } })
            )
        );
        fireEvent.click(screen.getByRole('button', { name: /refresh cache/i }));
        job.resolve('success');
        await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Cache refreshed'));
        media.fetchDuplicateMembers.mockResolvedValue({ data: { members: [] } });
        fireEvent.click(await screen.findByRole('button', { name: /Same Film/ }));

        await waitFor(() => expect(media.fetchDuplicateMembers).toHaveBeenCalledTimes(2));
        expect(screen.queryByText('/old/copy')).not.toBeInTheDocument();
    });

    it('keeps Resolve unavailable while a refresh is running', async () => {
        const group = { normalized_title: 'samefilm', title: 'Same Film', count: 2, ids: '1,2' };
        const copy = { id: 1, path: '/films/Same Film', live: { size_bytes: 1 } };
        media.fetchDuplicates.mockResolvedValue({ data: { duplicates: [group] } });
        media.fetchDuplicateMembers.mockResolvedValue({ data: { members: [copy] } });
        render(<MediaManagePage />);
        const openGroup = async () => {
            fireEvent.click(await screen.findByRole('button', { name: /Same Film/ }));
            return screen.findByRole('button', { name: /Resolve manually/ });
        };
        expect(await openGroup()).toBeEnabled();

        media.fetchDuplicates.mockResolvedValue({ data: { duplicates: [{ ...group }] } });
        fireEvent.click(screen.getByRole('button', { name: /refresh cache/i }));
        await waitFor(() =>
            expect(screen.getByRole('button', { name: /Resolve manually/ })).toBeDisabled()
        );
        job.resolve('success');
        await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Cache refreshed'));

        expect(await openGroup()).toBeEnabled();
    });

    it('keeps folder-collision Resolve unavailable until the reloaded list is in', async () => {
        const collision = { id: 9, normalized_title: 'clashfilm', count: 2, folders: '[]' };
        media.fetchDuplicates.mockResolvedValue({
            data: { duplicates: [], folder_collisions: [collision] },
        });
        render(<MediaManagePage />);
        const resolve = () => screen.getByRole('button', { name: /^Resolve$/ });
        await waitFor(() => expect(resolve()).toBeEnabled());

        let finishReload;
        media.fetchDuplicates.mockReturnValue(new Promise(r => (finishReload = r)));
        fireEvent.click(screen.getByRole('button', { name: /refresh cache/i }));
        await waitFor(() => expect(resolve()).toBeDisabled());
        job.resolve('success');
        await waitFor(() => expect(media.fetchDuplicates).toHaveBeenCalledTimes(2));
        const midReload = resolve().disabled;
        finishReload({ data: { duplicates: [], folder_collisions: [{ ...collision }] } });

        await waitFor(() => expect(resolve()).toBeEnabled());
        expect(midReload).toBe(true);
    });

    it('stays quiet when the page is left while the list reloads', async () => {
        const { unmount } = render(<MediaManagePage />);
        await waitFor(() => expect(media.fetchDuplicates).toHaveBeenCalledTimes(1));
        let finishReload;
        media.fetchDuplicates.mockReturnValue(new Promise(r => (finishReload = r)));
        fireEvent.click(screen.getByRole('button', { name: /refresh cache/i }));
        job.resolve('success');
        await waitFor(() => expect(media.fetchDuplicates).toHaveBeenCalledTimes(2));

        unmount();
        finishReload({ data: { duplicates: [] } });
        await new Promise(r => setTimeout(r, 50));

        expect(toast.success).not.toHaveBeenCalled();
    });

    it('says it lost track of the job when polling gives up, and still reloads', async () => {
        await clickRefresh();
        job.resolve('unreachable');

        await waitFor(() => expect(media.fetchDuplicates).toHaveBeenCalledTimes(2));
        expect(toast.error).toHaveBeenCalledWith(
            'Lost track of the cache refresh job; the list may be out of date'
        );
    });

    it('reports a refresh that was never queued', async () => {
        media.refreshLibrary.mockResolvedValue({ data: {} });

        await clickRefresh();

        await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Cache refresh failed'));
        expect(poll.pollJobUntilDone).not.toHaveBeenCalled();
        expect(media.fetchDuplicates).toHaveBeenCalledTimes(1);
    });
});

describe('MediaManagePage Export', () => {
    let saved;

    beforeEach(() => {
        vi.clearAllMocks();
        saved = [];
        URL.createObjectURL = vi.fn(blob => saved.push(blob) && 'blob:chub');
        URL.revokeObjectURL = vi.fn();
        vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
        media.fetchDuplicates.mockResolvedValue({ data: { duplicates: [] } });
        media.fetchCollections.mockResolvedValue({ data: { collections: [] } });
    });
    afterEach(() => {
        vi.restoreAllMocks();
        delete URL.createObjectURL;
        delete URL.revokeObjectURL;
    });

    const clickExport = () => {
        render(<MediaManagePage />);
        fireEvent.click(screen.getByRole('button', { name: 'Export' }));
    };

    it('saves the media the server sent', async () => {
        const items = [{ title: 'Heat' }, { title: 'Ronin' }];
        media.exportMedia.mockResolvedValue({ data: { data: items, format: 'json', count: 2 } });

        clickExport();

        await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Exported 2 media items'));
        expect(toast.success).toHaveBeenCalledTimes(1);
        expect(JSON.parse(await saved[0].text())).toEqual(items);
    });

    it('saves no file when the export fails', async () => {
        media.exportMedia.mockRejectedValue(new Error('Error exporting media'));

        clickExport();

        await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Error exporting media'));
        expect(saved).toEqual([]);
        expect(toast.success).not.toHaveBeenCalled();
    });
});

describe('MediaManagePage duplicate filter', () => {
    it('keeps the duplicate groups whose title holds the text typed, in any case', async () => {
        media.fetchCollections.mockResolvedValue({ data: { collections: [] } });
        media.fetchDuplicates.mockResolvedValue({
            data: {
                duplicates: [
                    { normalized_title: 'samefilm', title: 'Same Film', count: 2, ids: '1,2' },
                    { normalized_title: 'otherfilm', title: 'Other Film', count: 2, ids: '3,4' },
                ],
            },
        });
        render(<MediaManagePage />);
        await screen.findByRole('button', { name: /Same Film/ });

        fireEvent.change(screen.getByRole('textbox', { name: 'Filter duplicates by title' }), {
            target: { value: ' OTHER ' },
        });

        expect(screen.queryByRole('button', { name: /Same Film/ })).not.toBeInTheDocument();
        expect(screen.getByRole('button', { name: /Other Film/ })).toBeVisible();
    });
});

describe('MediaManagePage Collections', () => {
    beforeEach(() => {
        media.fetchDuplicates.mockResolvedValue({ data: { duplicates: [] } });
        media.fetchCollections.mockResolvedValue({
            data: { collections: [{ id: 1, title: 'Marvel Cinematic Universe', year: 2008 }] },
        });
    });

    it('lists Plex collections read-only and says where to change them', async () => {
        render(<MediaManagePage />);
        const section = (await screen.findByRole('heading', { name: 'Collections' })).closest(
            'section'
        );

        expect(within(section).getByText('Marvel Cinematic Universe')).toBeTruthy();
        expect(within(section).getByText(/Create, rename or delete them in Plex/)).toBeTruthy();
        expect(within(section).queryAllByRole('button')).toEqual([]);
    });
});

describe('MediaManagePage folder collisions', () => {
    const collision = {
        normalized_title: 'clash',
        count: 2,
        ids: '5,6',
        instances: 'sonarr,sonarr',
        titles: JSON.stringify(['Clash (US)', 'Clash (UK)']),
        identities: 'tvdb:9,row:6',
        folders: JSON.stringify(['/tv/Clash (US)', '/tv/Clash (UK)']),
    };
    const copies = [
        { id: 5, title: 'Clash (US)', instance_name: 'sonarr', live: { path: '/tv/Clash (US)' } },
        { id: 6, title: 'Clash (UK)', instance_name: 'sonarr', live: { path: '/tv/Clash (UK)' } },
    ];

    beforeEach(() => {
        media.fetchDuplicates.mockResolvedValue({
            data: { duplicates: [], folder_collisions: [collision] },
        });
        media.fetchCollections.mockResolvedValue({ data: { collections: [] } });
        media.fetchDuplicateMembers.mockResolvedValue({ data: { members: copies } });
    });

    const openResolve = async () => {
        render(<MediaManagePage />);
        fireEvent.click(await screen.findByRole('button', { name: /^Resolve$/ }));
        return screen.findByRole('dialog');
    };

    it('shows each copy beside its own id', async () => {
        render(<MediaManagePage />);

        expect(await screen.findByText('Clash (US)')).toHaveTextContent('Clash (US)[tvdb:9]');
        expect(screen.getByText('Clash (UK)')).toHaveTextContent('Clash (UK)[row:6]');
    });

    it('pairs a titled copy with its own id when an untitled copy comes first', async () => {
        media.fetchDuplicates.mockResolvedValue({
            data: {
                duplicates: [],
                folder_collisions: [
                    {
                        ...collision,
                        titles: JSON.stringify(['', 'Clash (UK)']),
                        identities: 'row:5,tvdb:9',
                        folders: JSON.stringify(['', '/tv/Clash (UK)']),
                    },
                ],
            },
        });
        render(<MediaManagePage />);

        expect(await screen.findByText('Clash (UK)')).toHaveTextContent('Clash (UK)[tvdb:9]');
        expect(screen.queryByText('[row:5]')).not.toBeInTheDocument();
    });

    it('keeps the picked copy, removes the other and reloads the list', async () => {
        media.resolveDuplicates.mockResolvedValue({ data: { removed: [5], failed: [] } });
        const dialog = await openResolve();
        fireEvent.click(await within(dialog).findByRole('radio', { name: /Clash \(UK\)/ }));
        fireEvent.click(within(dialog).getByRole('button', { name: /^Resolve$/ }));

        await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
        expect(media.resolveDuplicates).toHaveBeenCalledWith('clash', {
            keepId: 6,
            removeIds: [5],
            deleteFiles: false,
        });
        expect(toast.success).toHaveBeenCalledWith('Duplicate group resolved');
        await waitFor(() => expect(media.fetchDuplicates).toHaveBeenCalledTimes(2));
    });

    it('cannot be closed while the resolve runs, so its outcome still shows', async () => {
        let finish;
        media.resolveDuplicates.mockReturnValue(new Promise(r => (finish = r)));
        const dialog = await openResolve();
        fireEvent.click(await within(dialog).findByRole('radio', { name: /Clash \(UK\)/ }));
        fireEvent.click(within(dialog).getByRole('button', { name: /^Resolve$/ }));
        await within(dialog).findByRole('button', { name: 'Resolving...' });
        const cancel = within(dialog).getByRole('button', { name: 'Cancel' });

        fireEvent.keyDown(document, { key: 'Escape' });
        fireEvent.click(cancel);
        expect(screen.getByRole('dialog')).toBe(dialog);
        expect(cancel).toBeDisabled();

        finish({ data: { removed: [5], failed: [] } });
        await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Duplicate group resolved'));
        await waitFor(() => expect(media.fetchDuplicates).toHaveBeenCalledTimes(2));
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });

    it('stays open with the pick when the resolve fails', async () => {
        media.resolveDuplicates.mockRejectedValue(new Error('Keep id is not in the group'));
        const dialog = await openResolve();
        const keep = await within(dialog).findByRole('radio', { name: /Clash \(UK\)/ });
        fireEvent.click(keep);
        fireEvent.click(within(dialog).getByRole('button', { name: /^Resolve$/ }));

        await waitFor(() =>
            expect(toast.error).toHaveBeenCalledWith('Keep id is not in the group')
        );
        expect(screen.getByRole('dialog')).toBe(dialog);
        expect(keep).toBeChecked();
        expect(media.fetchDuplicates).toHaveBeenCalledTimes(1);
    });

    it('aborts the copy request when the dialog closes before it answers', async () => {
        media.fetchDuplicateMembers.mockReturnValue(new Promise(() => {}));
        const dialog = await openResolve();
        fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));

        await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
        expect(media.fetchDuplicateMembers.mock.calls[0][1].aborted).toBe(true);
    });

    it('says so when the copies cannot be loaded', async () => {
        media.fetchDuplicateMembers.mockRejectedValue(new Error('offline'));
        const dialog = await openResolve();

        expect(
            await within(dialog).findByText("Couldn't load copy details for this group.")
        ).toBeInTheDocument();
        expect(within(dialog).getByRole('button', { name: /^Resolve$/ })).toBeDisabled();
    });
});

describe('MediaManagePage Nestarr issues', () => {
    const nested = {
        id: 'n1',
        type: 'movie_in_movie',
        name: 'Child',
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
    const tableOf = text => screen.getByText(text).closest('section');

    beforeEach(() => {
        media.fetchDuplicates.mockResolvedValue({ data: { duplicates: [] } });
        media.fetchCollections.mockResolvedValue({ data: { collections: [] } });
    });

    const showIssues = async issues => {
        nestarr.getResults.mockResolvedValue({ data: { issues, warnings: [] } });
        render(<MediaManagePage />);
        await screen.findByText(`(${issues.length} issue${issues.length === 1 ? '' : 's'})`);
    };

    it('labels each issue by its type and offers Fix only on a nested folder', async () => {
        const issue = (id, type, extra = {}) => ({
            id,
            type,
            instance: 'sonarr',
            name: id,
            path: `/tv/${id}`,
            ...extra,
        });
        await showIssues([
            issue('a', 'arr_not_in_plex'),
            issue('b', 'plex_not_in_arr', { library_name: 'TV Shows' }),
            issue('c', 'stray_folder'),
            issue('d', 'stray_file'),
            issue('e', 'extra_video_in_folder', { video_files: ['e2.mkv'] }),
            issue('f', 'missing_file', { missing_files: ['f1.mkv'] }),
            issue('g', 'odd_case'),
            nested,
        ]);

        const labels = {
            a: 'Not in Plex',
            b: 'Not in ARR',
            c: 'Stray Folder',
            d: 'Stray File',
            e: 'Extra Video Files',
            f: 'Missing Files',
        };
        for (const [name, label] of Object.entries(labels)) {
            expect(within(tableOf(name)).getByText(label)).toBeInTheDocument();
        }
        expect(within(tableOf('/tv/g')).getByText('Odd Case')).toBeInTheDocument();
        expect(within(tableOf('Child')).getByText('Nested Folder')).toBeInTheDocument();
        expect(within(tableOf('b')).getByText('TV Shows')).toBeInTheDocument();
        expect(screen.getByText('Not recorded by sonarr: e2.mkv')).toBeInTheDocument();
        expect(screen.getByText('Recorded but not on disk: f1.mkv')).toBeInTheDocument();
        expect(screen.getAllByRole('button', { name: 'Fix' })).toHaveLength(1);
        expect(within(tableOf('Child')).getByRole('button', { name: 'Fix' })).toBeInTheDocument();
    });

    const openFix = async () => {
        await showIssues([nested]);
        fireEvent.click(screen.getByRole('button', { name: 'Fix' }));
        return screen.findByRole('dialog');
    };

    it('moves a nested item and drops its row', async () => {
        nestarr.preview.mockResolvedValue({
            data: {
                title: 'Child',
                current_path: nested.path,
                target_path: nested.suggested_path,
                rename_preview: [{ existing_path: '/a/old.mkv', new_path: '/b/new.mkv' }],
            },
        });
        nestarr.fix.mockResolvedValue({ data: {} });
        const dialog = await openFix();
        expect(await within(dialog).findByText('→ /b/new.mkv')).toBeInTheDocument();

        fireEvent.click(within(dialog).getByRole('button', { name: 'Confirm Move' }));

        await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
        expect(nestarr.fix).toHaveBeenCalledWith({
            instance_type: 'radarr',
            instance_name: 'radarr',
            media_id: 7,
            target_path: '/films/Child (2001)',
        });
        expect(toast.success).toHaveBeenCalledWith('Nested media item moved successfully');
        expect(screen.queryByText('Nested Folder')).not.toBeInTheDocument();
    });

    it('cannot be closed while the move runs, so its outcome still lands', async () => {
        let finish;
        nestarr.preview.mockResolvedValue({ data: { title: 'Child', rename_preview: [] } });
        nestarr.fix.mockReturnValue(new Promise(r => (finish = r)));
        const dialog = await openFix();
        fireEvent.click(await within(dialog).findByRole('button', { name: 'Confirm Move' }));
        await within(dialog).findByRole('button', { name: 'Moving...' });

        fireEvent.keyDown(document, { key: 'Escape' });
        fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
        expect(screen.getByRole('dialog')).toBe(dialog);

        finish({ data: {} });
        await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
        expect(toast.success).toHaveBeenCalledWith('Nested media item moved successfully');
        expect(screen.queryByText('Nested Folder')).not.toBeInTheDocument();
    });

    it('keeps the row and the dialog when the move fails', async () => {
        nestarr.preview.mockResolvedValue({ data: { title: 'Child', rename_preview: [] } });
        nestarr.fix.mockRejectedValue(new Error('Target folder already exists'));
        const dialog = await openFix();
        fireEvent.click(await within(dialog).findByRole('button', { name: 'Confirm Move' }));

        await waitFor(() =>
            expect(toast.error).toHaveBeenCalledWith('Target folder already exists')
        );
        expect(screen.getByRole('dialog')).toBe(dialog);
        expect(screen.getByText('Nested Folder')).toBeInTheDocument();
    });

    it('closes with a message when the preview fails', async () => {
        nestarr.preview.mockRejectedValue(new Error('offline'));
        await openFix();

        await waitFor(() =>
            expect(toast.error).toHaveBeenCalledWith('Failed to load preview: offline')
        );
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
        expect(screen.getByText('Nested Folder')).toBeInTheDocument();
    });
});

describe('MediaManagePage Nestarr scan warnings', () => {
    const SKIPPED = 'Unmatched check skipped for plex/Movies: Plex could not be refreshed.';

    beforeEach(() => {
        media.fetchDuplicates.mockResolvedValue({ data: { duplicates: [] } });
        media.fetchCollections.mockResolvedValue({ data: { collections: [] } });
    });

    it('shows the checks the last scan skipped in a status region that was there first', async () => {
        nestarr.getResults.mockResolvedValue({ data: { issues: [], warnings: [SKIPPED] } });
        render(<MediaManagePage />);
        const regions = screen.getAllByRole('status');

        const line = await screen.findByText(SKIPPED);
        expect(regions).toContain(line.closest('[role="status"]'));
    });
});
