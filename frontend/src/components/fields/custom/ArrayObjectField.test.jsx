/** Guards the open editor against a removal above it, and the row's button semantics. */
import { useState } from 'react';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { UIStateProvider } from '../../../contexts/UIStateContext.jsx';
import { SETTINGS_SCHEMA } from '../../../utils/constants/settings_schema.js';

vi.mock('../../../hooks/useInstancesData', () => ({
    useInstancesData: () => ({ instancesData: {} }),
}));
vi.mock('../../../contexts/ToastContext.jsx', () => ({
    useToast: () => ({ success() {}, error() {} }),
}));
const probes = vi.hoisted(() => []);
vi.mock('../../../utils/api/system.js', () => ({
    systemAPI: {
        listAllowedRoots: () => Promise.resolve({ data: { roots: ['/kometa'] } }),
        listDirectory: (path, options = {}) => {
            probes.push([path, !!options.checkWrite]);
            return Promise.resolve({ data: { directories: [] } });
        },
        createDirectory: () => Promise.resolve(),
    },
}));

const { ArrayObjectField } = await import('./ArrayObjectField.jsx');
const { apiCore } = await import('../../../utils/api/core.js');

const field = {
    key: 'items',
    label: 'Items',
    type: 'object_array',
    fields: [{ key: 'name', type: 'text', label: 'Name' }],
};
const rows = ['Alpha', 'Bravo', 'Charlie', 'Delta'].map(name => ({ name }));

function Harness({ onChange }) {
    const [value, setValue] = useState(rows);
    return (
        <ArrayObjectField
            field={field}
            value={value}
            onChange={next => {
                setValue(next);
                onChange(next);
            }}
        />
    );
}

const openRow = name =>
    fireEvent.click(screen.getByRole('button', { name: new RegExp(`^${name}`) }));
const rename = text => fireEvent.change(screen.getByLabelText('Name'), { target: { value: text } });
const removeFirstRow = () =>
    fireEvent.click(screen.getByRole('button', { name: 'Remove Drive Location 1' }));
const lastSaved = onChange => onChange.mock.calls.at(-1)[0].map(row => row.name);

describe('ArrayObjectField', () => {
    it('saves the open draft to its own row after a row above is removed', () => {
        const onChange = vi.fn();
        render(<Harness onChange={onChange} />);

        openRow('Charlie');
        rename('Charlie 2');
        removeFirstRow();
        fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));

        expect(lastSaved(onChange)).toEqual(['Bravo', 'Charlie 2', 'Delta']);
    });

    it('does not duplicate the last row when a row above it is removed', () => {
        const onChange = vi.fn();
        render(<Harness onChange={onChange} />);

        openRow('Delta');
        rename('Delta 2');
        removeFirstRow();
        fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));

        expect(lastSaved(onChange)).toEqual(['Bravo', 'Charlie', 'Delta 2']);
    });

    it('exposes each row summary as a button that reports its expanded state', () => {
        render(<Harness onChange={() => {}} />);
        const row = screen.getByRole('button', { name: /^Bravo/ });

        expect(row).toHaveAttribute('aria-expanded', 'false');
        fireEvent.click(row);
        expect(row).toHaveAttribute('aria-expanded', 'true');
        expect(row).not.toContainElement(
            screen.getByRole('button', { name: 'Remove Drive Location 2' })
        );
    });

    it('does not open a row while the field is disabled', () => {
        render(<ArrayObjectField field={field} value={rows} onChange={() => {}} disabled />);
        const row = screen.getByRole('button', { name: /^Alpha/ });

        expect(row).toBeDisabled();
        fireEvent.click(row);

        expect(screen.queryByRole('button', { name: 'Save Changes' })).toBeNull();
    });

    it('opens a row whose schema has no fields array', () => {
        render(
            <ArrayObjectField
                field={{ key: 'items', label: 'Items' }}
                value={[{ name: 'Alpha' }]}
                onChange={() => {}}
            />
        );
        openRow('Alpha');
        expect(screen.getByRole('button', { name: 'Save Changes' })).toBeInTheDocument();
    });

    it('renders always-expanded cards whose schema has no fields array', () => {
        render(
            <ArrayObjectField
                field={{ key: 'items', label: 'Items', alwaysExpanded: true }}
                value={[{ name: 'Alpha' }]}
                onChange={() => {}}
            />
        );
        expect(screen.getByText('Alpha')).toBeInTheDocument();
    });

    it("keeps a card's un-submitted tag text with its row when a row above is removed", () => {
        const labelarr = {
            key: 'mappings',
            label: 'Mappings',
            type: 'object_array',
            displayType: 'labelarr',
            alwaysExpanded: true,
            fields: [
                { key: 'app_instance', type: 'dropdown', label: 'ARR' },
                { key: 'labels', type: 'array', label: 'Labels' },
                { key: 'enabled', type: 'check_box', label: 'Enabled' },
            ],
        };
        function LabelarrHarness() {
            const [value, setValue] = useState(
                ['a', 'b', 'c'].map(name => ({ app_instance: name, labels: [`${name}-label`] }))
            );
            return <ArrayObjectField field={labelarr} value={value} onChange={setValue} />;
        }
        render(<LabelarrHarness />);
        const tagInputOf = label =>
            within(screen.getByText(label).closest('.rounded-xl')).getByRole('combobox', {
                name: 'Labels',
            });

        fireEvent.change(tagInputOf('b-label'), { target: { value: 'kids' } });
        fireEvent.click(screen.getByRole('button', { name: 'Remove mapping 1' }));

        expect(tagInputOf('b-label')).toHaveValue('kids');
        expect(tagInputOf('c-label')).toHaveValue('');
    });

    it("opens a GDrive location's picker with the schema's write check", async () => {
        const gdriveList = SETTINGS_SCHEMA.find(m => m.key === 'sync_gdrive').fields.find(
            f => f.key === 'gdrive_list'
        );
        render(
            <ArrayObjectField
                field={gdriveList}
                value={[{ name: 'Posters', id: 'abc', location: '/kometa' }]}
                onChange={() => {}}
            />,
            { wrapper: UIStateProvider }
        );

        fireEvent.click(screen.getByTitle('Browse folders'));

        await waitFor(() => expect(probes).toEqual([['/kometa', true]]));
    });

    it('sums up each saved Plex border rule by what it matches and its mode', () => {
        const rulesList = SETTINGS_SCHEMA.find(m => m.key === 'border_replacerr').fields.find(
            f => f.key === 'rules'
        );
        const saved = [
            {
                name: 'Kids',
                match: 'genre',
                value: 'Animation',
                mode: 'skip',
                colors: [],
                width: 9,
            },
            {
                name: 'Crime',
                match: 'label',
                value: 'Noir',
                mode: 'except',
                colors: ['#00ff00'],
                width: 40,
            },
        ];
        render(<ArrayObjectField field={rulesList} value={saved} onChange={() => {}} />, {
            wrapper: UIStateProvider,
        });

        const rows = ['Kids', 'Crime'].map(name =>
            screen.getByRole('button', { name: new RegExp(`^${name}`) })
        );
        expect(
            rows.map(row => [row.textContent.includes('skip'), row.textContent.includes('except')])
        ).toEqual([
            [true, false],
            [false, true],
        ]);
        expect(within(rows[0]).getByText('genre: Animation')).toBeTruthy();
        expect(within(rows[1]).getByTitle('Color 1: #00ff00')).toBeTruthy();
        expect(rows.map(row => row.textContent.match(/\d+px/)?.[0] ?? null)).toEqual([
            null,
            '40px',
        ]);
    });

    it('starts a new Plex border rule on a label match, as its card says', () => {
        const rulesList = SETTINGS_SCHEMA.find(m => m.key === 'border_replacerr').fields.find(
            f => f.key === 'rules'
        );
        render(<ArrayObjectField field={rulesList} value={[]} onChange={() => {}} />, {
            wrapper: UIStateProvider,
        });

        fireEvent.click(screen.getByRole('button', { name: 'Add new plex rule' }));

        expect(screen.getByLabelText(/^Match/).value).toBe('label');
    });
});

describe('Plex rule value suggestions', () => {
    const rulesList = SETTINGS_SCHEMA.find(m => m.key === 'border_replacerr').fields.find(
        f => f.key === 'rules'
    );
    const json = (body, status = 200) =>
        new Response(JSON.stringify(body), {
            status,
            headers: { 'content-type': 'application/json' },
        });

    beforeEach(() => {
        apiCore.clearCache();
    });
    afterEach(() => vi.unstubAllGlobals());

    let view = null;
    const openNewRule = () => {
        view = render(<ArrayObjectField field={rulesList} value={[]} onChange={() => {}} />, {
            wrapper: UIStateProvider,
        });
        fireEvent.click(screen.getByRole('button', { name: 'Add new plex rule' }));
        return screen.getByLabelText(/^Value/);
    };
    const suggested = input =>
        [...document.getElementById(input.getAttribute('list')).options].map(o => o.value);

    it("suggests Plex's values for the rule's match, and follows a change of match", async () => {
        const plex = { label: ['Adults', 'Kids'], genre: ['Crime'] };
        vi.stubGlobal(
            'fetch',
            vi.fn(async url => {
                const match = new URL(url, 'http://chub').searchParams.get('match');
                return json({ success: true, data: { values: plex[match] } });
            })
        );
        const input = openNewRule();
        await waitFor(() => expect(suggested(input)).toEqual(['Adults', 'Kids']));

        fireEvent.change(screen.getByLabelText(/^Match/), { target: { value: 'genre' } });

        await waitFor(() => expect(suggested(input)).toEqual(['Crime']));
        expect(screen.queryByText('Plex values unavailable: type the value.')).toBeNull();
    });

    it("drops the old match's values while the new ones load, and when they fail", async () => {
        let failGenre = null;
        vi.stubGlobal(
            'fetch',
            vi.fn(url => {
                const match = new URL(url, 'http://chub').searchParams.get('match');
                if (match === 'label') {
                    return Promise.resolve(json({ success: true, data: { values: ['Kids'] } }));
                }
                return new Promise(resolve => {
                    failGenre = () => resolve(json({ success: false, message: 'down' }, 502));
                });
            })
        );
        const input = openNewRule();
        await waitFor(() => expect(suggested(input)).toEqual(['Kids']));

        fireEvent.change(screen.getByLabelText(/^Match/), { target: { value: 'genre' } });
        await waitFor(() => expect(failGenre).not.toBeNull());
        const whileLoading = suggested(input);
        failGenre();
        await screen.findByText('Plex values unavailable: type the value.');

        expect([whileLoading, suggested(input)]).toEqual([[], []]);
    });

    it('stops asking Plex when the editor closes', async () => {
        const signals = [];
        vi.stubGlobal(
            'fetch',
            vi.fn((_url, init) => {
                signals.push(init.signal);
                return new Promise(() => {});
            })
        );
        openNewRule();
        await waitFor(() => expect(signals).toHaveLength(1));

        view.unmount();

        expect(signals[0].aborted).toBe(true);
    });

    it("keeps the new match's values when the old request's abort lands after them", async () => {
        vi.stubGlobal(
            'fetch',
            vi.fn((url, init) => {
                if (new URL(url, 'http://chub').searchParams.get('match') === 'genre') {
                    return Promise.resolve(json({ success: true, data: { values: ['Crime'] } }));
                }
                return new Promise((_resolve, reject) => {
                    init.signal.addEventListener('abort', () =>
                        setTimeout(() => reject(new DOMException('Aborted', 'AbortError')), 20)
                    );
                });
            })
        );
        const input = openNewRule();

        fireEvent.change(screen.getByLabelText(/^Match/), { target: { value: 'genre' } });
        await waitFor(() => expect(suggested(input)).toEqual(['Crime']));
        await new Promise(resolve => setTimeout(resolve, 60));

        expect(suggested(input)).toEqual(['Crime']);
    });

    it("says Plex can't answer only for the match that failed", async () => {
        vi.stubGlobal(
            'fetch',
            vi.fn(url =>
                new URL(url, 'http://chub').searchParams.get('match') === 'label'
                    ? Promise.resolve(json({ success: false, message: 'down' }, 502))
                    : new Promise(() => {})
            )
        );
        openNewRule();
        await screen.findByText('Plex values unavailable: type the value.');

        fireEvent.change(screen.getByLabelText(/^Match/), { target: { value: 'genre' } });

        expect(screen.queryByText('Plex values unavailable: type the value.')).toBeNull();
    });

    it('says when Plex cannot answer, and the value can still be typed', async () => {
        vi.stubGlobal(
            'fetch',
            vi.fn(async () =>
                json(
                    { success: false, message: "Plex's values could not be read: see the log." },
                    502
                )
            )
        );
        const input = openNewRule();

        await screen.findByText('Plex values unavailable: type the value.');
        fireEvent.change(input, { target: { value: 'Kids' } });
        expect([input.value, suggested(input)]).toEqual(['Kids', []]);
    });
});
