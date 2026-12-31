/** Guards when Poster Renamerr and Asset Renamerr show their music fields (real schema + the page's filter). */
import { SETTINGS_SCHEMA } from './settings_schema.js';
import { API_KEYS, GENERAL_SETTINGS_SCHEMA } from './general_settings_schema.js';
import { shouldShowField } from '../forms/conditionalFields.js';

const MUSIC_FIELDS = ['music_source_dirs', 'music_lock_artist_art', 'music_lma_sidecars'];
// These do nothing without a Lidarr, so they go with it even when set.
const ONLINE_FIELDS = ['artist_sources', 'album_sources', 'music_online_replaces'];
const instances = { radarr: { Films: {} }, lidarr: { Music: {} } };

const visibleKeys = (moduleData, moduleKey = 'poster_renamerr') =>
    SETTINGS_SCHEMA.find(m => m.key === moduleKey)
        .fields.filter(f => shouldShowField(f, moduleData, { instances }))
        .map(f => f.key);

it('hides the music fields while a configured Lidarr is not selected', () => {
    const keys = visibleKeys({ instances: ['Films'] });

    [...MUSIC_FIELDS, ...ONLINE_FIELDS].forEach(k => expect(keys).not.toContain(k));
});

it('shows the music fields once a Lidarr is selected under Instances', () => {
    expect(visibleKeys({ instances: ['Films', 'Music'] })).toEqual(
        expect.arrayContaining([...MUSIC_FIELDS, ...ONLINE_FIELDS])
    );
});

it('keeps each music field that holds a saved value after the Lidarr is deselected', () => {
    const keys = visibleKeys({
        instances: ['Films'],
        music_source_dirs: ['/art/music'],
        music_lock_artist_art: true,
        music_lma_sidecars: false,
        artist_sources: ['local'],
    });

    expect(keys).toEqual(expect.arrayContaining(['music_source_dirs', 'music_lock_artist_art']));
    expect(keys).not.toContain('music_lma_sidecars');
    expect(keys).not.toContain('artist_sources');
});

it.each([
    ['hides', { instances: ['Films'] }, false],
    ['shows', { instances: ['Films', 'Music'] }, true],
    ['keeps', { instances: ['Films'], music_source_dirs: ['/art/music'] }, true],
])("%s Asset Renamerr's music folders for %o", (_, data, shown) => {
    expect(visibleKeys(data, 'asset_renamerr').includes('music_source_dirs')).toBe(shown);
});

it('has every API key on the General page and none of them on the Dashboard list', () => {
    const [toggles] = GENERAL_SETTINGS_SCHEMA.flatMap(s => s.fields).filter(
        f => f.key === 'dashboard_modules'
    );
    API_KEYS.forEach(key => {
        expect(GENERAL_SETTINGS_SCHEMA.map(s => s.key)).toContain(key);
        expect(toggles.options.map(o => o.value)).not.toContain(key);
    });
    expect(API_KEYS).toContain('audiodb');
});
