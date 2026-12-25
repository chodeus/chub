import { fireEvent, render, screen } from '@testing-library/react';
import { InstanceCard } from './InstanceCard';

const LIBRARIES = [
    { title: 'Movies', type: 'movie', enabled: true },
    { title: 'TV Shows', type: 'show', enabled: false },
    { title: 'Music', type: 'artist', enabled: false },
];
const card = (onSaveLibraries, plexLibraries = LIBRARIES) => (
    <InstanceCard
        instance={{ name: 'plex_main', url: 'http://plex' }}
        serviceType="plex"
        plexLibraries={plexLibraries}
        onFetchLibraries={() => {}}
        onSaveLibraries={onSaveLibraries}
    />
);
const library = title => screen.getByRole('button', { name: new RegExp(title) });

describe('InstanceCard Plex libraries', () => {
    it('saves the ticked titles in the order Plex lists them', () => {
        const onSave = vi.fn();
        render(card(onSave));
        fireEvent.click(screen.getByLabelText('Show details'));
        expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
        fireEvent.click(library('Music'));
        fireEvent.click(library('TV Shows'));
        fireEvent.click(library('Movies'));
        fireEvent.click(screen.getByRole('button', { name: 'Save' }));
        expect(onSave).toHaveBeenCalledWith(['TV Shows', 'Music']);
    });

    it('keeps an unsaved tick when the card is collapsed, and drops it on a refresh', () => {
        const { rerender } = render(card(vi.fn()));
        fireEvent.click(screen.getByLabelText('Show details'));
        fireEvent.click(library('Music'));
        fireEvent.click(screen.getByLabelText('Hide details'));
        fireEvent.click(screen.getByLabelText('Show details'));
        expect(library('Music')).toHaveAttribute('aria-pressed', 'true');
        expect(screen.getByText('Unsaved changes')).toBeInTheDocument();
        rerender(card(vi.fn(), [...LIBRARIES]));
        expect(library('Music')).toHaveAttribute('aria-pressed', 'false');
        expect(screen.queryByText('Unsaved changes')).toBeNull();
    });
});
