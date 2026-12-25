/** Guards that a stored 0 is shown rather than blanked, and a list as one entry per line. */
import { render, screen, fireEvent } from '@testing-library/react';
import { TextareaField } from './TextareaField.jsx';

describe('TextareaField', () => {
    it('shows a stored 0', () => {
        render(
            <TextareaField field={{ key: 'notes', label: 'Notes' }} value={0} onChange={() => {}} />
        );
        expect(screen.getByLabelText('Notes')).toHaveValue('0');
    });

    it('shows a stored list as one entry per line and hands back the text', () => {
        const onChange = vi.fn();
        render(
            <TextareaField
                field={{ key: 'titles', label: 'Titles' }}
                value={['Crazy, Stupid, Love', 'Up']}
                onChange={onChange}
            />
        );
        const box = screen.getByLabelText('Titles');
        expect(box).toHaveValue('Crazy, Stupid, Love\nUp');

        fireEvent.change(box, { target: { value: 'Crazy, Stupid, Love\nUp\n' } });

        expect(onChange).toHaveBeenCalledWith('Crazy, Stupid, Love\nUp\n');
    });
});
