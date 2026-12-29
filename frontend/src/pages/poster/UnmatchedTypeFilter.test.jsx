// The type filter through the real useApiData: UnmatchedAssetsPage.test.jsx stubs that hook.
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { UIStateProvider } from '../../contexts/UIStateContext.jsx';

const none = vi.fn().mockResolvedValue({ data: {} });
const fetchUnmatchedDetails = vi.fn();
vi.mock('../../utils/api/posters.js', () => ({
    postersAPI: {
        fetchUnmatchedDetails,
        fetchUnmatchedArtwork: none,
        fetchRecentlyMatched: none,
        getThumbnailUrl: () => '',
    },
}));
const updateConfig = vi.fn();
vi.mock('../../utils/api/config.js', () => ({ configAPI: { updateConfig } }));
vi.mock('../../utils/api/modules.js', () => ({ modulesAPI: { fetchRunStates: none } }));
vi.mock('../../hooks/useStreamToken.js', () => ({ useStreamToken: () => null }));
const toast = { success: vi.fn(), error: vi.fn() };
vi.mock('../../contexts/ToastContext.jsx', () => ({ useToast: () => toast }));

const UnmatchedAssetsPage = (await import('./UnmatchedAssetsPage.jsx')).default;

const TYPES = ['movies', 'series', 'seasons'];
const NOT_RELOADED = 'Saved, but the list could not be loaded again';
const row = { total: 1, unmatched: 1, percent_complete: 0 };
let hidden;
let reload; // settles the read of the list that a click starts

const details = () => ({
    data: {
        unmatched: { movies: [], series: [], collections: [] },
        summary: Object.fromEntries(
            [...TYPES.filter(key => !hidden.includes(key)), 'grand_total'].map(key => [key, row])
        ),
        types: TYPES,
        hidden_types: hidden,
    },
});

const chip = name =>
    within(screen.getByRole('group', { name: 'Types to show and count' })).getByRole('button', {
        name,
    });

const open = async () => {
    const page = render(
        <MemoryRouter>
            <UIStateProvider>
                <UnmatchedAssetsPage />
            </UIStateProvider>
        </MemoryRouter>
    );
    await screen.findByRole('group', { name: 'Types to show and count' });
    fetchUnmatchedDetails.mockImplementation(
        () => new Promise((resolve, reject) => (reload = { resolve, reject }))
    );
    return page;
};

/** Click the chip `name`, up to where the page reads the list again. */
const click = async name => {
    reload = null;
    await userEvent.click(chip(name));
    await waitFor(() => expect(reload).not.toBeNull());
};

beforeEach(() => {
    hidden = [];
    toast.error.mockClear();
    fetchUnmatchedDetails.mockReset().mockImplementation(async () => details());
    updateConfig.mockReset().mockImplementation(async change => {
        hidden = change.unmatched_assets.hidden_types;
    });
});

it('keeps a saved choice when the list could not be loaded again', async () => {
    await open();
    await click('Movies');
    await act(async () => reload.reject(new Error('timeout')));

    expect(toast.error).toHaveBeenCalledExactlyOnceWith(NOT_RELOADED);
    expect(chip('Movies')).toHaveAttribute('aria-pressed', 'false');

    await click('Seasons');
    expect(updateConfig).toHaveBeenLastCalledWith({
        unmatched_assets: { hidden_types: ['movies', 'seasons'] },
    });
    await act(async () => reload.resolve(details()));
    expect(chip('Seasons')).toHaveAttribute('aria-pressed', 'false');
    expect(toast.error).toHaveBeenCalledTimes(1);
});

it('keeps the page, its chips off, while the list loads again', async () => {
    await open();
    await click('Movies');

    expect(chip('Series')).toBeDisabled();
    await act(async () => reload.resolve(details()));
    expect(chip('Series')).toBeEnabled();
});

it('shows no error when the page is left while the list loads again', async () => {
    const { unmount } = await open();
    await click('Movies');
    unmount();
    await act(async () => reload.resolve(details()));

    expect(toast.error).not.toHaveBeenCalled();
});
