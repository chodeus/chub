// The page test mocks useApiData; these run the real one and the real pollJobUntilDone.
import { act, renderHook, waitFor } from '@testing-library/react';

const mockPostersAPI = {
    listPlexMetadataByMedia: vi.fn(),
    enqueuePlexMetadataScan: vi.fn(),
};
vi.mock('../../utils/api/posters.js', () => ({ postersAPI: mockPostersAPI }));
const mockJobsAPI = { tailJobLog: vi.fn() };
vi.mock('../../utils/api/jobs.js', () => ({ jobsAPI: mockJobsAPI }));
const toast = { success: vi.fn(), error: vi.fn(), warning: vi.fn() };
vi.mock('../../contexts/ToastContext.jsx', () => ({ useToast: () => toast }));

const { usePlexBundleScan } = await import('./usePlexBundleScan.js');

const bundle = (i, extra = {}) => ({
    bundle_path: `/plex/Metadata/Movies/${i}.bundle`,
    rating_key: i,
    title: `Movie ${i}`,
    year: 2000,
    variants: [{ path: `/plex/Metadata/Movies/${i}.bundle/Uploads/posters/p${i}`, active: false }],
    ...extra,
});
const range = (from, to) => Array.from({ length: to - from }, (_, k) => bundle(from + k));
const page = (bundles, total) => ({
    success: true,
    data: { bundles, total, stats: { bundle_count: total }, transcoder: null },
});

beforeEach(() => {
    vi.clearAllMocks();
});

describe('usePlexBundleScan paged read', () => {
    it('0 bundles: one request, empty list, results stay hidden', async () => {
        mockPostersAPI.listPlexMetadataByMedia.mockResolvedValue(page([], 0));
        const { result } = renderHook(() => usePlexBundleScan());
        await waitFor(() => expect(result.current.byMedia.data).not.toBeNull());
        expect(mockPostersAPI.listPlexMetadataByMedia).toHaveBeenCalledTimes(1);
        expect(result.current.bundles).toEqual([]);
        expect(result.current.hasScanned).toBe(false);
    });

    it('exactly 500: one request, results shown', async () => {
        mockPostersAPI.listPlexMetadataByMedia.mockResolvedValue(page(range(0, 500), 500));
        const { result } = renderHook(() => usePlexBundleScan());
        await waitFor(() => expect(result.current.bundles).toHaveLength(500));
        expect(mockPostersAPI.listPlexMetadataByMedia).toHaveBeenCalledTimes(1);
        expect(result.current.hasScanned).toBe(true);
    });

    it('1001: three requests at offsets 0, 500, 1000, every bundle kept in order', async () => {
        mockPostersAPI.listPlexMetadataByMedia.mockImplementation(async ({ offset }) =>
            page(range(offset, Math.min(offset + 500, 1001)), 1001)
        );
        const { result } = renderHook(() => usePlexBundleScan());
        await waitFor(() => expect(result.current.bundles).toHaveLength(1001));
        expect(mockPostersAPI.listPlexMetadataByMedia.mock.calls.map(c => c[0].offset)).toEqual([
            0, 500, 1000,
        ]);
        expect(result.current.bundles[1000].rating_key).toBe(1000);
        expect(result.current.bundleTrees.size).toBe(1001);
    });

    it('a later page failing fails the whole read, with no partial list', async () => {
        mockPostersAPI.listPlexMetadataByMedia.mockImplementation(async ({ offset }) => {
            if (offset === 0) return page(range(0, 500), 600);
            throw Object.assign(new Error('boom'), { status: 500 });
        });
        const { result } = renderHook(() => usePlexBundleScan());
        await waitFor(() => expect(result.current.byMedia.error).toBeTruthy());
        expect(result.current.bundles).toEqual([]);
    });
});

describe('usePlexBundleScan refreshScan', () => {
    it('deletes made during a scan stay hidden; ones from before are unhidden once it lands', async () => {
        const b = bundle(1, {
            variants: [
                { path: 'A', active: false },
                { path: 'B', active: false },
            ],
        });
        mockPostersAPI.listPlexMetadataByMedia.mockResolvedValue(page([b], 1));
        let finish;
        mockPostersAPI.enqueuePlexMetadataScan.mockResolvedValue({ data: { job_id: 7 } });
        mockJobsAPI.tailJobLog.mockImplementation(
            () => new Promise(r => (finish = () => r({ data: { status: 'success' } })))
        );
        const { result } = renderHook(() => usePlexBundleScan());
        await waitFor(() => expect(result.current.bundles).toHaveLength(1));
        act(() => result.current.setDeletedPaths(new Set(['A'])));
        let p;
        act(() => {
            p = result.current.refreshScan();
        });
        await waitFor(() => expect(mockJobsAPI.tailJobLog).toHaveBeenCalled());
        act(() => result.current.setDeletedPaths(prev => new Set([...prev, 'B'])));
        await act(async () => {
            finish();
            await p;
        });
        expect(result.current.bundles[0].variants.map(v => v.path)).toEqual(['A']);
        expect(result.current.scanning).toBe(false);
    });

    it('a newer scan supersedes an older one: the older never clears the spinner', async () => {
        mockPostersAPI.listPlexMetadataByMedia.mockResolvedValue(page([bundle(1)], 1));
        mockPostersAPI.enqueuePlexMetadataScan
            .mockResolvedValueOnce({ data: { job_id: 1 } })
            .mockResolvedValueOnce({ data: { job_id: 2 } });
        const resolvers = {};
        mockJobsAPI.tailJobLog.mockImplementation(
            id => new Promise(r => (resolvers[id] = () => r({ data: { status: 'success' } })))
        );
        const { result } = renderHook(() => usePlexBundleScan());
        await waitFor(() => expect(result.current.bundles).toHaveLength(1));
        let first;
        let second;
        act(() => {
            first = result.current.refreshScan();
        });
        await waitFor(() => expect(resolvers[1]).toBeDefined());
        act(() => {
            second = result.current.refreshScan();
        });
        await waitFor(() => expect(resolvers[2]).toBeDefined());
        const readsBefore = mockPostersAPI.listPlexMetadataByMedia.mock.calls.length;
        await act(async () => {
            resolvers[1]();
            await first;
        });
        expect(result.current.scanning).toBe(true);
        expect(mockPostersAPI.listPlexMetadataByMedia.mock.calls.length).toBe(readsBefore);
        await act(async () => {
            resolvers[2]();
            await second;
        });
        expect(result.current.scanning).toBe(false);
    });
});
