/** Guards when Poster Renamerr shows its music fields (real schema + the page's filter). */
import { SETTINGS_SCHEMA } from './settings_schema.js';
import { shouldShowField } from '../forms/conditionalFields.js';

const MUSIC_FIELDS = ['music_source_dirs', 'music_lock_artist_art', 'music_lma_sidecars'];
const instances = { radarr: { Films: {} }, lidarr: { Music: {} } };

const visibleKeys = moduleData =>
    SETTINGS_SCHEMA.find(m => m.key === 'poster_renamerr')
        .fields.filter(f => shouldShowField(f, moduleData, { instances }))
        .map(f => f.key);

it('hides the music fields while a configured Lidarr is not selected', () => {
    const keys = visibleKeys({ instances: ['Films'] });

    MUSIC_FIELDS.forEach(k => expect(keys).not.toContain(k));
});

it('shows the music fields once a Lidarr is selected under Instances', () => {
    expect(visibleKeys({ instances: ['Films', 'Music'] })).toEqual(
        expect.arrayContaining(MUSIC_FIELDS)
    );
});

it('keeps each music field that holds a saved value after the Lidarr is deselected', () => {
    const keys = visibleKeys({
        instances: ['Films'],
        music_source_dirs: ['/art/music'],
        music_lock_artist_art: true,
        music_lma_sidecars: false,
    });

    expect(keys).toEqual(expect.arrayContaining(['music_source_dirs', 'music_lock_artist_art']));
    expect(keys).not.toContain('music_lma_sidecars');
});
