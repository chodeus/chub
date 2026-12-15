/** Which band look fields each Band Style and Inner Edge choice shows (real schema + the page's filter). */
import { SETTINGS_SCHEMA } from './settings_schema.js';
import { shouldShowField } from '../forms/conditionalFields.js';

const BAND_KEYS = [
    'band_style',
    'gradient_direction',
    'inner_edge',
    'inner_edge_width',
    'glow_color',
    'glow_opacity',
    'corner_radius',
];

const shownKeys = data =>
    SETTINGS_SCHEMA.find(m => m.key === 'border_replacerr')
        .fields.filter(f => BAND_KEYS.includes(f.key) && shouldShowField(f, data, {}))
        .map(f => f.key);

it.each([
    ['solid', 'none', ['band_style', 'inner_edge', 'corner_radius']],
    ['gradient', 'none', ['band_style', 'gradient_direction', 'inner_edge', 'corner_radius']],
    ['solid', 'fade', ['band_style', 'inner_edge', 'inner_edge_width', 'corner_radius']],
    [
        'solid',
        'glow',
        [
            'band_style',
            'inner_edge',
            'inner_edge_width',
            'glow_color',
            'glow_opacity',
            'corner_radius',
        ],
    ],
])('Band Style "%s" with Inner Edge "%s" shows %j', (band_style, inner_edge, keys) => {
    expect(shownKeys({ band_style, inner_edge })).toEqual(keys);
});
