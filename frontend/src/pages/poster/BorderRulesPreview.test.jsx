/** Assets → Border Replacerr rule cards: Preview asks the server to draw that saved rule. */
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { UIStateProvider } from '../../contexts/UIStateContext.jsx';

vi.mock('react-router', () => ({
    Link: ({ children, ...rest }) => <a {...rest}>{children}</a>,
}));
vi.mock('../../contexts/ToastContext.jsx', () => ({
    useToast: () => ({ success() {}, error() {}, warning() {}, info() {} }),
}));
vi.mock('../../contexts/ConfirmContext.jsx', () => ({ useConfirm: () => vi.fn() }));

const BorderPreviewPage = (await import('./BorderPreviewPage.jsx')).default;
const { apiCore } = await import('../../utils/api/core.js');

const json = body =>
    new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'content-type': 'application/json' },
    });

const RULES = [
    { name: 'Noir', match: 'label', value: 'Noir', mode: 'skip', colors: [] },
    {
        name: 'Kids',
        match: 'genre',
        value: 'Kids',
        mode: 'include',
        colors: ['#00ff00'],
        width: 40,
    },
];

// Only HTTP is faked: the page, its preview hook and apiCore are real.
const previewRequests = [];
beforeEach(() => {
    apiCore.clearCache();
    previewRequests.length = 0;
    vi.stubGlobal(
        'fetch',
        vi.fn(async (url, init = {}) => {
            const path = String(url).split('?')[0];
            if (path.endsWith('/border-replacerr/preview') && init.method === 'POST') {
                previewRequests.push(new URL(url, 'http://chub').searchParams.get('rule'));
                return json({ success: true, data: { previews: [], mode: 'color' } });
            }
            if (path.endsWith('/preview/options')) {
                return json({
                    success: true,
                    data: { options: [{ value: 'current', label: 'Now' }] },
                });
            }
            if (path.endsWith('/config')) {
                return json({ success: true, data: { border_replacerr: { rules: RULES } } });
            }
            return json({ success: true, data: {} });
        })
    );
});
afterEach(() => vi.unstubAllGlobals());

const card = async name => (await screen.findByText(name, { selector: 'span' })).closest('div.p-3');

it('previews a rule from its card until the rule chip is cleared; a skip rule has no preview', async () => {
    render(<BorderPreviewPage />, { wrapper: UIStateProvider });
    const kids = await card('Kids');
    await waitFor(() => expect(previewRequests).toEqual([null]));

    fireEvent.click(within(kids).getByRole('button', { name: 'Preview' }));
    await waitFor(() => expect(previewRequests).toEqual([null, '1']));
    const chip = screen.getByRole('button', { name: 'Rule: Kids' });
    fireEvent.click(chip);

    await waitFor(() => expect(previewRequests).toEqual([null, '1', null]));
    expect(screen.queryByRole('button', { name: 'Rule: Kids' })).toBeNull();
    expect(within(await card('Noir')).queryByRole('button')).toBeNull();
    expect(within(kids).getByText('40px')).toBeTruthy();
});
