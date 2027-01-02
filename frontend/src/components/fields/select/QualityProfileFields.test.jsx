/** The pickers list the chosen instances' profiles and say what is wrong with each. */
import { render, screen, fireEvent, within } from '@testing-library/react';

const api = vi.hoisted(() => ({ profiles: {} }));

vi.mock('../../../contexts/ToastContext.jsx', () => ({
    useToast: () => ({ success() {}, error() {} }),
}));
vi.mock('../../../utils/api/core.js', async importOriginal => ({
    ...(await importOriginal()),
    apiCore: {
        get: url =>
            url === '/quality-profiles' && api.profiles
                ? Promise.resolve({ data: { profiles: api.profiles } })
                : Promise.reject(new Error('offline')),
    },
}));

const { QualityProfileField, QualityProfilesField } = await import('./QualityProfileFields.jsx');

const main = { name: 'Main', upgrades_allowed: true };
const fel = { name: 'FEL', upgrades_allowed: false };
const other = { name: 'A Sonarr of the same name', upgrades_allowed: false };
const UNPICKED = 'Pick a profile: without one, no movie is protected.';

const UNREAD = "CHUB couldn't read the profiles of Radarr. Check that it is enabled and running.";

const show = async (
    profiles,
    { value = '', instances = ['Radarr', 'Radarr4k'], wantsUpgrades = false } = {}
) => {
    api.profiles = profiles && { radarr: profiles, sonarr: { Radarr: [other] } };
    const onChange = vi.fn();
    render(
        <QualityProfileField
            field={{
                key: 'fel_profile',
                label: 'Quality Profile',
                profile_types: ['radarr'],
                wants_upgrades: wantsUpgrades,
                unpicked_message: UNPICKED,
            }}
            value={value}
            instances={instances}
            onChange={onChange}
        />
    );
    await vi.waitFor(() => expect(screen.queryByText('Loading…')).toBeNull());
    const select = screen.getByRole('combobox', { name: 'Quality Profile' });
    return { select, onChange, labels: () => [...select.options].map(o => o.textContent) };
};

describe('QualityProfileField', () => {
    it('lists each profile once, and says which allows upgrades or is missing somewhere', async () => {
        const { select, onChange, labels } = await show({
            Radarr: [main],
            Radarr4k: [main, fel],
            Other: [{ name: 'Not picked', upgrades_allowed: false }],
        });

        expect(labels()).toEqual([
            'Pick a profile…',
            'FEL (not in Radarr)',
            'Main (allows upgrades)',
        ]);
        expect(screen.getByText(UNPICKED)).toBeVisible();
        fireEvent.change(select, { target: { value: 'FEL' } });
        expect(onChange).toHaveBeenCalledWith('FEL');
    });

    it('names the profiles with upgrades off where the movies are to be upgraded', async () => {
        const { labels } = await show(
            { Radarr: [main, { ...fel, upgrades_allowed: true }], Radarr4k: [main, fel] },
            { wantsUpgrades: true }
        );

        expect(labels()).toEqual(['Pick a profile…', 'FEL (upgrades are off)', 'Main']);
    });

    it('shows a name saved in other capitals as the profile Radarr has', async () => {
        const { select, labels } = await show({ Radarr4k: [fel] }, { value: ' fel ' });

        expect(labels()).toEqual(['Pick a profile…', 'FEL']);
        expect(select.selectedOptions[0].textContent).toBe('FEL');
        expect(screen.queryByText(/without one/)).toBeNull();
    });

    it('takes one name in two capitals as one profile, as Tagarr does', async () => {
        const lower = { ...fel, name: 'fel' };
        const { labels } = await show({ Radarr: [fel], Radarr4k: [lower] }, { value: 'FEL' });

        expect(labels()).toEqual(['Pick a profile…', 'FEL']);
    });

    it('keeps a saved name that no instance has', async () => {
        const { select } = await show({ Radarr4k: [main] }, { value: 'Gone' });

        expect(select.selectedOptions[0].textContent).toBe('Gone (not in Radarr4k)');
    });

    it('names the instance it could not read and keeps the saved name', async () => {
        const { select } = await show({ Radarr: null, Radarr4k: [fel] }, { value: 'FEL' });

        expect(screen.getByText(UNREAD)).toBeVisible();
        expect(select.selectedOptions[0].textContent).toBe('FEL');
    });

    it('names every instance it could not read', async () => {
        await show({ Radarr: null, Radarr4k: null });

        expect(screen.getByText(/of Radarr, Radarr4k. Check that they are enabled/)).toBeVisible();
    });

    it('says so when CHUB itself does not answer', async () => {
        const { select } = await show(null, { value: 'FEL' });

        expect(screen.getByText("CHUB couldn't read the quality profiles.")).toBeVisible();
        expect(select.selectedOptions[0].textContent).toBe('FEL');
    });

    it('asks for an instance when none is picked', async () => {
        const { labels } = await show({ Radarr: [main] }, { instances: ['Sonarr'] });

        expect(labels()).toEqual(['Pick an instance first']);
    });
});

const TYPES = ['radarr', 'sonarr', 'lidarr'];

const showList = async (profiles, value, instances = ['Radarr', 'TV'], flags = {}) => {
    api.profiles = profiles;
    const onChange = vi.fn();
    const field = {
        key: 'exclude_profiles',
        label: 'Exclude Profiles',
        profile_types: TYPES,
        ...flags,
    };
    const { container } = render(
        <QualityProfilesField
            field={field}
            value={value}
            instances={instances}
            onChange={onChange}
        />
    );
    await vi.waitFor(() => expect(screen.queryByText('Loading…')).toBeNull());
    const select = screen.getByRole('combobox', { name: 'Exclude Profiles' });
    const options = () => [...select.options].map(o => o.textContent);
    return { select, onChange, options, page: within(container) };
};

describe('QualityProfilesField', () => {
    const PROFILES = { radarr: { Radarr: [main, fel] }, sonarr: { TV: [main], Off: [other] } };

    it('offers each profile once with the picked instances that have it', async () => {
        const { select, options, onChange } = await showList(PROFILES, []);

        expect(options()).toEqual(['Add a profile…', 'FEL (Radarr)', 'Main (Radarr; TV)']);
        fireEvent.change(select, { target: { value: 'Main' } });
        expect(onChange).toHaveBeenCalledWith(['Main']);
    });

    it('takes a picked one off again, and gives the list no order', async () => {
        const { onChange, options, page } = await showList(PROFILES, ['FEL', 'Main']);

        expect(options()).toEqual(['All options added']);
        expect(page.queryByText('1.')).toBeNull();
        fireEvent.click(page.getByRole('button', { name: 'Remove FEL (Radarr)' }));
        expect(onChange).toHaveBeenCalledWith(['Main']);
    });

    it('says when no picked instance has a saved profile', async () => {
        const { page } = await showList(PROFILES, ['Old Name', 'Main']);

        expect(
            page.getByText('No picked instance has Old Name. Add its new name, or remove it.')
        ).toBeVisible();
        expect(page.getByRole('button', { name: 'Remove Old Name' })).toBeVisible();
    });

    it('does not call a profile gone when its instance could not be read', async () => {
        const { page } = await showList({ radarr: { Radarr: null }, sonarr: { TV: [main] } }, [
            'FEL',
        ]);

        expect(page.getByText(UNREAD)).toBeVisible();
        expect(page.queryByText(/No picked instance has/)).toBeNull();
    });

    it('does not call the list complete when it has no profile to offer', async () => {
        const { options } = await showList({ radarr: { Radarr: null }, sonarr: {} }, []);

        expect(options()).toEqual(['No profiles to pick from']);
    });

    it('asks for an instance when none is picked', async () => {
        const { options } = await showList(PROFILES, [], []);

        expect(options()).toEqual(['Pick an instance first']);
    });

    it('offers every instance to a module that covers all when none is picked', async () => {
        const all = { none_picked_is_all: true };
        const { options } = await showList(PROFILES, [], [], all);

        expect(options()).toEqual([
            'Add a profile…',
            'A Sonarr of the same name (Off)',
            'FEL (Radarr)',
            'Main (Radarr; TV)',
        ]);
    });

    it('offers only the picked ones to that module once it has some', async () => {
        const all = { none_picked_is_all: true };
        const { options } = await showList(PROFILES, [], ['TV'], all);

        expect(options()).toEqual(['Add a profile…', 'Main (TV)']);
    });
});
