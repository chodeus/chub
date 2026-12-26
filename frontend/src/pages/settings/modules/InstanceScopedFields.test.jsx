/** Settings that list what the module's picked instances have follow the pick, before it is saved. */
import { render, screen, fireEvent } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { UIStateProvider } from '../../../contexts/UIStateContext.jsx';

const INSTANCES = { radarr: { Radarr: {}, Radarr4k: {} }, plex: { Main: {}, Attic: {} } };
const CONFIG = {
    tagarr: { instances: ['Radarr'], protect_fel: false, fel_profile: '' },
    poster_cleanarr: { instances: ['Main'], mode: 'report', excluded_libraries: [] },
};
const PROFILES = {
    radarr: {
        Radarr: [{ name: 'Main', upgrades_allowed: true }],
        Radarr4k: [{ name: 'FEL', upgrades_allowed: false }],
    },
};
const LIBRARIES = { Main: [{ title: 'Films' }], Attic: [{ title: 'Old Films' }] };

vi.mock('../../../utils/api/core.js', async importOriginal => ({
    ...(await importOriginal()),
    apiCore: {
        get: url => {
            if (url === '/quality-profiles')
                return Promise.resolve({ data: { profiles: PROFILES } });
            if (url === '/instances') return Promise.resolve({ data: INSTANCES });
            if (url.startsWith('/plex/'))
                return Promise.resolve({ data: { libraries: LIBRARIES } });
            return Promise.reject(new Error(`offline: ${url}`));
        },
    },
}));
vi.mock('../../../utils/api/config.js', () => ({
    configAPI: {
        fetchConfig: () => Promise.resolve({ data: CONFIG }),
        fetchSection: () => Promise.resolve({ data: { instances: INSTANCES } }),
        updateConfig: vi.fn(),
    },
}));
vi.mock('../../../contexts/ToastContext.jsx', () => ({
    useToast: () => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() }),
}));

const { ModuleSettingsPage } = await import('./ModuleSettingsPage.jsx');

const picker = () => screen.queryByRole('combobox', { name: 'Quality Profile' });
const labels = () => [...picker().options].map(o => o.textContent);

const open = module =>
    render(
        <UIStateProvider>
            <MemoryRouter initialEntries={[`/settings/modules/${module}`]}>
                <Routes>
                    <Route path="/settings/modules/:moduleKey" element={<ModuleSettingsPage />} />
                </Routes>
            </MemoryRouter>
        </UIStateProvider>
    );

it("Tagarr's profile picker shows only while its switch is on", async () => {
    open('tagarr');
    const toggle = await screen.findByRole('switch', { name: /Keep Full Layers/ });
    expect(picker()).toBeNull();

    fireEvent.click(toggle);
    await vi.waitFor(() => expect(labels()).toEqual(['Pick a profile…', 'Main (allows upgrades)']));

    fireEvent.click(await screen.findByRole('button', { name: /Radarr4k/ }));
    expect(labels()).toEqual([
        'Pick a profile…',
        'FEL (not in Radarr)',
        'Main (allows upgrades; not in Radarr4k)',
    ]);

    fireEvent.click(toggle);
    expect(picker()).toBeNull();
});

it("Poster Cleanarr's Exclude Libraries lists the picked Plex server's", async () => {
    open('poster_cleanarr');

    expect(await screen.findByRole('checkbox', { name: 'Films' })).toBeVisible();
    expect(screen.queryByRole('checkbox', { name: 'Old Films' })).toBeNull();
});
