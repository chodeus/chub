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
};
const nestarr = { getResults: vi.fn(() => Promise.resolve({ data: null })) };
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
