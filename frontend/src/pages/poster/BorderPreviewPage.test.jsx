import { render, screen } from '@testing-library/react';
import { UIStateProvider } from '../../contexts/UIStateContext.jsx';

// Every mock is hoisted above the import of the page under test.
const mockBorderAPI = {
    fetchOptions: vi.fn(),
    fetchBorders: vi.fn(),
    generatePreview: vi.fn(),
    fileUrl: (...parts) => `/f/${parts.join('/')}`,
};
vi.mock('../../utils/api/border_replacerr.js', () => ({ borderReplacerrAPI: mockBorderAPI }));
vi.mock('../../utils/api/config.js', () => ({
    configAPI: {
        fetchConfig: async () => ({ data: { border_replacerr: { border_colors: [] } } }),
    },
}));
vi.mock('react-router', () => ({
    Link: ({ children, ...rest }) => <a {...rest}>{children}</a>,
}));
vi.mock('../../contexts/ToastContext.jsx', () => ({ useToast: () => ({}) }));
vi.mock('../../contexts/ConfirmContext.jsx', () => ({ useConfirm: () => vi.fn() }));

// The preview's call is the only one that shows an error toast.
let preview = null;
vi.mock('../../hooks/useApiData.js', () => ({
    useApiData: ({ options }) => ({
        data: options?.showErrorToast ? { data: preview } : null,
        isLoading: false,
        error: null,
        refresh: vi.fn(),
    }),
}));

const BorderPreviewPage = (await import('./BorderPreviewPage.jsx')).default;

const card = { token: 't1', title: 'Alien', kind: 'movie', color: '#FF0000' };

describe('BorderPreviewPage preview summary', () => {
    it.each([
        [{ mode: 'image', border_count: 1, border_width: 26 }, 'Mode: Image (1 variant)'],
        [{ mode: 'image', border_count: 3 }, 'Mode: Image (3 variants)'],
        [{ mode: 'color', border_width: 0, palette_size: 1 }, 'Border width: 0pxPalette: 1 color'],
        [
            { mode: 'color', border_width: 10, palette_size: 2 },
            'Border width: 10pxPalette: 2 colors',
        ],
        [
            { mode: 'remove', border_width: 26 },
            'Border width: 26pxNo borders or colors configured — previewing the "remove border" path.',
        ],
        [{ mode: 'color', palette_size: 0, active_holiday: 'Xmas' }, 'Active holiday: Xmas'],
        [
            {
                mode: 'color',
                border_width: 26,
                season: { mode: 'remove', border_width: 10, crop: 26 },
            },
            'Border width: 26pxSeason posters: no border, 26px crop',
        ],
        [
            {
                mode: 'remove',
                border_width: 26,
                season: { mode: 'remove', border_width: 0, crop: 0 },
            },
            'Border width: 26pxSeason posters: no border, 0px cropNo borders or colors configured — previewing the "remove border" path.',
        ],
        [
            {
                mode: 'remove',
                border_width: 26,
                season: { mode: 'color', border_width: 60, crop: 60 },
            },
            'Border width: 26pxSeason posters: own colors, 60px',
        ],
    ])('%j reads %s', async (data, line) => {
        preview = { previews: [card], ...data };
        render(<BorderPreviewPage />, { wrapper: UIStateProvider });
        const summary = (await screen.findByText(line.split(':')[0] + ':')).closest('div');
        expect(summary.textContent).toBe(line);
        expect(screen.getByText('Alien')).toBeInTheDocument();
    });

    it('shows no summary or empty state before a preview arrives', async () => {
        preview = null;
        render(<BorderPreviewPage />, { wrapper: UIStateProvider });
        await screen.findByText('Preview');
        expect(screen.queryByText(/No borders or colors configured/)).toBeNull();
        expect(screen.queryByText('No matched posters yet')).toBeNull();
    });

    it.each([
        ['series', 'Series'],
        ['artist', 'Artist'],
        ['album', 'Album'],
        ['collection', 'Collection'],
    ])('labels a poster of kind %s as %s', async (kind, label) => {
        preview = { mode: 'remove', previews: [{ token: 't4', title: 'Queen', kind }] };
        render(<BorderPreviewPage />, { wrapper: UIStateProvider });
        expect(await screen.findByText('Queen')).toBeInTheDocument();
        expect(screen.getByText(label, { exact: true })).toBeInTheDocument();
    });

    it('names the artist of an album', async () => {
        const jazz = { token: 't5', title: 'Jazz', kind: 'album', artist: 'Queen' };
        preview = { mode: 'remove', previews: [jazz] };
        render(<BorderPreviewPage />, { wrapper: UIStateProvider });
        expect(await screen.findByText('Album · Queen')).toBeInTheDocument();
    });

    it('says a poster on the exclusion list is not bordered', async () => {
        const skipped = { token: 't2', title: 'Skipped', kind: 'movie', excluded: true };
        preview = { mode: 'color', border_width: 26, palette_size: 1, previews: [skipped] };
        render(<BorderPreviewPage />, { wrapper: UIStateProvider });
        expect(await screen.findByText('Excluded: not bordered')).toBeInTheDocument();
    });

    // The stored style is the browser's normal form: no default 'to bottom', 'to right bottom'.
    it.each([
        ['vertical', ''],
        ['horizontal', 'to right, '],
        ['diagonal', 'to right bottom, '],
    ])('shows a %s gradient card as a swatch of its colors that way', async (direction, css) => {
        const blended = {
            token: 't3',
            title: 'Blend',
            kind: 'movie',
            gradient: ['#ff0000', '#0000ff'],
            gradient_direction: direction,
        };
        preview = { mode: 'color', border_width: 26, palette_size: 2, previews: [blended] };
        render(<BorderPreviewPage />, { wrapper: UIStateProvider });
        const swatch = (await screen.findByText('Gradient')).previousSibling;
        expect(swatch.style.backgroundImage).toBe(
            `linear-gradient(${css}rgb(255, 0, 0), rgb(0, 0, 255))`
        );
    });

    it('says no poster is matched yet when a preview has none', async () => {
        preview = { mode: 'color', border_width: 26, palette_size: 1, previews: [] };
        render(<BorderPreviewPage />, { wrapper: UIStateProvider });
        expect(await screen.findByText('No matched posters yet')).toBeInTheDocument();
    });
});
