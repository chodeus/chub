/** Guards per-instance ids, array suggestions, which value a key adds, and that TagInputField's label and ARIA reach the input. */
import { useState } from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import { TagInput } from './TagInput.jsx';
import { TagInputField } from '../../custom/TagInputField.jsx';

describe('TagInput', () => {
    // jsdom lays nothing out, so it has no scrollIntoView
    beforeEach(() => {
        Element.prototype.scrollIntoView = vi.fn();
    });
    afterEach(() => {
        delete Element.prototype.scrollIntoView;
    });

    it('gives each instance its own listbox and description ids', () => {
        render(
            <>
                <TagInput items={[]} suggestions={['logo']} />
                <TagInput items={[]} suggestions={['logo']} />
            </>
        );
        const inputs = screen.getAllByRole('combobox');
        inputs.forEach(input => fireEvent.focus(input));

        const controls = inputs.map(input => input.getAttribute('aria-controls'));
        expect(new Set(controls).size).toBe(2);
        controls.forEach(id =>
            expect(document.getElementById(id)).toHaveAttribute('role', 'listbox')
        );
        const described = inputs.map(input => input.getAttribute('aria-describedby'));
        expect(new Set(described).size).toBe(2);
    });

    it('still filters and adds array suggestions', () => {
        const onItemsChange = vi.fn();
        render(
            <TagInput
                items={[]}
                suggestions={['logo', 'background']}
                onItemsChange={onItemsChange}
            />
        );
        fireEvent.change(screen.getByRole('combobox'), { target: { value: 'back' } });
        fireEvent.click(screen.getByRole('option', { name: 'background' }));

        expect(onItemsChange).toHaveBeenCalledWith(['background']);
    });

    // Keeps its own items, as the settings form does.
    function ListOnly({ items: start = [], ...props }) {
        const [items, setItems] = useState(start);
        return (
            <TagInput
                items={items}
                onItemsChange={setItems}
                suggestions={['hdr10plus', 'hdr10', 'sdr']}
                allowCustom={false}
                {...props}
            />
        );
    }
    const chips = () =>
        screen.queryAllByRole('button', { name: /^Remove item: / }).map(b => b.ariaLabel.slice(13));

    it.each([
        ['Enter', 'hdr10'],
        [',', 'hdr10'],
        ['Enter', ' HDR10 '],
    ])('adds the listed value on "%s" when "%s" is its name', (key, typed) => {
        render(<ListOnly />);
        const input = screen.getByRole('combobox');
        fireEvent.change(input, { target: { value: typed } });
        fireEvent.keyDown(input, { key });

        expect(chips()).toEqual(['hdr10']);
        expect(input).toHaveValue('');
    });

    it.each(['hdr', 'hdr11'])('adds nothing for "%s", which is no listed value', typed => {
        render(<ListOnly />);
        const input = screen.getByRole('combobox');
        fireEvent.change(input, { target: { value: typed } });
        fireEvent.keyDown(input, { key: 'Enter' });

        expect(chips()).toEqual([]);
        expect(input).toHaveValue(typed);
    });

    it('matches the case of a listed value where the field asks for it', () => {
        render(<ListOnly caseSensitive />);
        const input = screen.getByRole('combobox');
        fireEvent.change(input, { target: { value: 'SDR' } });
        fireEvent.keyDown(input, { key: 'Enter' });

        expect(chips()).toEqual([]);
    });

    it('adds the option ArrowDown focuses when nothing is typed', () => {
        render(<ListOnly />);
        const input = screen.getByRole('combobox');
        fireEvent.focus(input);
        fireEvent.keyDown(input, { key: 'ArrowDown' });
        fireEvent.keyDown(input, { key: 'Enter' });

        expect(chips()).toEqual(['hdr10plus']);
    });

    it('scrolls the list to the option the arrow keys focus', () => {
        render(<ListOnly />);
        const input = screen.getByRole('combobox');
        fireEvent.focus(input);
        expect(Element.prototype.scrollIntoView).not.toHaveBeenCalled();

        fireEvent.keyDown(input, { key: 'ArrowUp' });

        const { mock } = Element.prototype.scrollIntoView;
        expect(mock.contexts).toEqual([screen.getByRole('option', { name: 'sdr' })]);
        expect(mock.calls).toEqual([[{ block: 'nearest' }]]);
    });

    it.each([
        ['isComposing', { isComposing: true }],
        ['key code 229, as Safari sends it', { keyCode: 229 }],
    ])('leaves Enter to an input method that is still composing: %s', (_name, composing) => {
        render(<ListOnly />);
        const input = screen.getByRole('combobox');
        fireEvent.change(input, { target: { value: 'hdr10' } });

        fireEvent.keyDown(input, { key: 'Enter', ...composing });
        expect(chips()).toEqual([]);
        expect(input).toHaveValue('hdr10');

        fireEvent.keyDown(input, { key: 'Enter', keyCode: 13 });
        expect(chips()).toEqual(['hdr10']);
    });

    it('offers only values that are not picked yet', () => {
        render(<ListOnly items={['HDR10plus']} />);
        const input = screen.getByRole('combobox');
        fireEvent.focus(input);
        expect(screen.getAllByRole('option').map(o => o.textContent)).toEqual(['hdr10', 'sdr']);

        fireEvent.keyDown(input, { key: 'ArrowDown' });
        fireEvent.keyDown(input, { key: 'Enter' });
        expect(chips()).toEqual(['HDR10plus', 'hdr10']);
    });

    it('opens no empty list once every value is picked', () => {
        render(<ListOnly items={['hdr10plus', 'hdr10', 'sdr']} />);
        const input = screen.getByRole('combobox');
        fireEvent.focus(input);

        expect(screen.queryByRole('listbox')).toBeNull();
        expect(input).toHaveAttribute('aria-expanded', 'false');
        expect(input).not.toHaveAttribute('aria-controls');
    });

    it('still adds typed text as it is where any value is allowed', () => {
        render(<ListOnly allowCustom />);
        const input = screen.getByRole('combobox');
        fireEvent.change(input, { target: { value: 'HDR10 ' } });
        fireEvent.keyDown(input, { key: 'Enter' });

        expect(chips()).toEqual(['HDR10']);
    });

    it('offers a listed value typed with spaces around it', () => {
        render(<ListOnly />);
        fireEvent.change(screen.getByRole('combobox'), { target: { value: ' SDR ' } });

        expect(screen.getAllByRole('option').map(o => o.textContent)).toEqual(['sdr']);
        expect(screen.queryByRole('status')).toBeNull();
    });

    it.each([
        ['an unlisted value', false, 'dv', 'No matching suggestions'],
        ['a picked value', false, 'SDR ', '"SDR" is already added'],
        ['a new value where any is allowed', true, ' dv', 'Press Enter to add "dv"'],
        ['a picked value where any is allowed', true, 'SDR', '"SDR" is already added'],
    ])('says what Enter does with %s', (_name, allowCustom, value, text) => {
        render(<ListOnly items={['sdr']} allowCustom={allowCustom} />);
        const input = screen.getByRole('combobox');
        fireEvent.change(input, { target: { value } });
        expect(screen.getByRole('status')).toHaveTextContent(text);

        fireEvent.keyDown(input, { key: 'Enter' });
        expect(chips()).toEqual(text.startsWith('Press') ? ['sdr', 'dv'] : ['sdr']);
    });

    it('says nothing about a typed space once every value is picked', () => {
        render(<ListOnly items={['hdr10plus', 'hdr10', 'sdr']} allowCustom />);
        fireEvent.change(screen.getByRole('combobox'), { target: { value: ' ' } });

        expect(screen.queryByRole('listbox')).toBeNull();
    });

    it('points aria-controls at the listbox only while it is rendered', () => {
        render(<TagInput items={[]} suggestions={['logo']} />);
        const input = screen.getByRole('combobox');
        expect(input).not.toHaveAttribute('aria-controls');

        fireEvent.focus(input);
        expect(document.getElementById(input.getAttribute('aria-controls'))).toHaveAttribute(
            'role',
            'listbox'
        );

        fireEvent.keyDown(input, { key: 'Escape' });
        expect(input).not.toHaveAttribute('aria-controls');
    });

    it('points aria-activedescendant at the option ArrowDown focuses', () => {
        render(<TagInput items={[]} suggestions={['logo', 'background']} />);
        const input = screen.getByRole('combobox');
        fireEvent.focus(input);
        expect(input).not.toHaveAttribute('aria-activedescendant');

        fireEvent.keyDown(input, { key: 'ArrowDown' });
        const [first] = screen.getAllByRole('option');
        expect(first.id).not.toBe('');
        expect(input).toHaveAttribute('aria-activedescendant', first.id);
    });

    it('renders a duplicated suggestion once', () => {
        render(<TagInput items={[]} suggestions={['logo', 'logo', 'background']} />);
        fireEvent.focus(screen.getByRole('combobox'));

        expect(screen.getAllByRole('option')).toHaveLength(2);
        expect(screen.getAllByRole('option', { name: 'logo' })).toHaveLength(1);
    });

    it('clears its pending blur timer on unmount', () => {
        vi.useFakeTimers();
        try {
            const { unmount } = render(<TagInput items={[]} suggestions={['logo']} />);
            const before = vi.getTimerCount();
            fireEvent.blur(screen.getByRole('combobox'));
            expect(vi.getTimerCount()).toBe(before + 1);
            unmount();
            expect(vi.getTimerCount()).toBe(before);
        } finally {
            vi.useRealTimers();
        }
    });
});

describe('TagInputField', () => {
    it('names the input by its field label and describes it by the field text', () => {
        render(
            <TagInputField
                field={{ key: 'asset_types', label: 'Asset Types', description: 'Which types' }}
                value={[]}
                onChange={() => {}}
            />
        );
        const input = screen.getByRole('combobox', { name: 'Asset Types' });

        expect(input).toHaveAttribute('id', 'field-asset_types');
        expect(input).toHaveAccessibleDescription(/Which types/);
    });
});
