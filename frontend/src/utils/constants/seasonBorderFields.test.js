/** Which season border fields each Season Posters choice shows (real schema + the page's filter). */
import { SETTINGS_SCHEMA } from './settings_schema.js';
import { shouldShowField } from '../forms/conditionalFields.js';

const seasonKeys = data =>
    SETTINGS_SCHEMA.find(m => m.key === 'border_replacerr')
        .fields.filter(f => f.key.startsWith('season_') && shouldShowField(f, data, {}))
        .map(f => f.key);

it.each([
    ['inherit', ['season_border_mode']],
    ['remove', ['season_border_mode', 'season_border_width']],
    ['colors', ['season_border_mode', 'season_border_colors', 'season_border_width']],
])('Season Posters "%s" shows %j', (mode, keys) => {
    expect(seasonKeys({ season_border_mode: mode })).toEqual(keys);
});
