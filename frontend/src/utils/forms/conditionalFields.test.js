import { describe, expect, it } from 'vitest';

import { resolveCheckWritable, shouldShowField } from './conditionalFields';
import { SETTINGS_SCHEMA } from '../constants/settings_schema.js';

// `api_flag` exists because only the server can stat the service-account
// keyfile — a path that is set but missing still means the shared client.
describe('api_flag condition', () => {
    const notice = {
        key: 'shared_client_id_notice',
        conditional: {
            field: 'gdrive_sa_location',
            condition: 'api_flag',
            api_lookup: 'gdrive_credentials',
            value: 'shared_client_id',
        },
    };

    const show = apiData => shouldShowField(notice, {}, apiData);

    it('shows when the server reports the shared client is in use', () => {
        expect(show({ gdrive_credentials: { shared_client_id: true } })).toBe(true);
    });

    it('hides when the server reports real credentials', () => {
        expect(show({ gdrive_credentials: { shared_client_id: false } })).toBe(false);
    });

    it('shows even when a service-account path is set, if the server says shared', () => {
        expect(
            shouldShowField(
                notice,
                { gdrive_sa_location: '/config/missing.json', client_id: '' },
                { gdrive_credentials: { shared_client_id: true } }
            )
        ).toBe(true);
    });

    it('hides rather than false-alarms before the flag has loaded', () => {
        expect(show({})).toBe(false);
        expect(show({ gdrive_credentials: {} })).toBe(false);
        expect(shouldShowField(notice, {})).toBe(false);
    });

    it('treats a non-boolean flag as not set', () => {
        expect(show({ gdrive_credentials: { shared_client_id: 'true' } })).toBe(false);
        expect(show({ gdrive_credentials: { shared_client_id: 1 } })).toBe(false);
    });
});

describe('existing conditions still evaluate', () => {
    it('is_empty reads the single dependent field', () => {
        const field = { conditional: { field: 'gdrive_sa_location', condition: 'is_empty' } };
        expect(shouldShowField(field, { gdrive_sa_location: '' })).toBe(true);
        expect(shouldShowField(field, { gdrive_sa_location: '/sa.json' })).toBe(false);
    });

    it('equals compares against the schema value', () => {
        const field = { conditional: { field: 'mode', condition: 'equals', value: 'kometa' } };
        expect(shouldShowField(field, { mode: 'kometa' })).toBe(true);
        expect(shouldShowField(field, { mode: 'plex' })).toBe(false);
    });

    it('shows a field with no conditional at all', () => {
        expect(shouldShowField({ key: 'plain' }, {})).toBe(true);
    });
});

// A move deletes the source file, so only then must CHUB be able to write a source folder.
describe('resolveCheckWritable', () => {
    const field = (moduleKey, key) =>
        SETTINGS_SCHEMA.find(m => m.key === moduleKey).fields.find(f => f.key === key);
    const posterSources = field('poster_renamerr', 'source_dirs');
    const musicSources = field('poster_renamerr', 'music_source_dirs');
    const assetSources = field('asset_renamerr', 'source_dirs');

    it.each([
        [{ apply_method: 'kometa', action_type: 'move' }, true],
        [{ action_type: 'move' }, true],
        [{ apply_method: 'kometa', action_type: 'copy' }, false],
        [{ apply_method: 'kometa', action_type: 'hardlink' }, false],
        [{ apply_method: 'plex', action_type: 'move' }, false],
        [{ apply_method: 'kometa', action_type: 'move', run_border_replacerr: true }, false],
    ])('checks poster and music art source folders for %o: %s', (form, expected) => {
        expect([posterSources, musicSources].map(f => resolveCheckWritable(f, form))).toEqual([
            expected,
            expected,
        ]);
    });

    it.each([
        [{ apply_method: 'kometa', action_type: 'move' }, true],
        [{ apply_method: 'kometa', action_type: 'copy' }, false],
        [{ apply_method: 'plex', action_type: 'move' }, false],
    ])('checks asset source folders for %o: %s', (form, expected) => {
        expect(resolveCheckWritable(assetSources, form)).toBe(expected);
    });

    it('keeps an always-checked folder checked and an unchecked one unchecked', () => {
        const form = { apply_method: 'plex', action_type: 'copy' };
        expect(resolveCheckWritable(field('poster_renamerr', 'destination_dir'), form)).toBe(true);
        expect(resolveCheckWritable(field('asset_renamerr', 'tmdb_language'), form)).toBe(false);
    });
});

describe('instance_type_selected condition', () => {
    const instances = { radarr: { Films: {} }, lidarr: { Music: {} } };
    const field = {
        key: 'music_dirs',
        conditional: {
            field: 'instances',
            condition: 'instance_type_selected',
            value: 'lidarr',
            api_lookup: 'instances',
        },
    };
    const shown = (formData, f = field) => shouldShowField(f, formData, { instances });

    it('shows when one of the selected instances is of that type', () => {
        expect(shown({ instances: ['Films', 'Music'] })).toBe(true);
    });

    it('hides when an instance of that type exists but is not selected', () => {
        expect(shown({ instances: ['Films'] })).toBe(false);
    });

    it.each([undefined, null, [], 'Music'])('hides when the selection is %j', selection => {
        expect(shown({ instances: selection })).toBe(false);
    });

    it('hides a selected name that no instance carries any more', () => {
        expect(shown({ instances: ['Gone'] })).toBe(false);
    });

    it('shows for a name that an instance of that type shares with another service', () => {
        const shared = { radarr: { Main: {} }, lidarr: { Main: {} } };
        expect(shouldShowField(field, { instances: ['Main'] }, { instances: shared })).toBe(true);
    });

    it('hides before the instances have loaded', () => {
        expect(shouldShowField(field, { instances: ['Music'] }, {})).toBe(false);
    });

    describe('with show_when_set', () => {
        const kept = { ...field, conditional: { ...field.conditional, show_when_set: true } };

        it.each([[['/art']], ['/art'], [true]])('keeps a field whose own value is %j', value => {
            expect(shown({ instances: ['Films'], music_dirs: value }, kept)).toBe(true);
        });

        it.each([[[]], [''], [false], [null], [undefined]])(
            'hides a field whose own value is %j',
            value => {
                expect(shown({ instances: ['Films'], music_dirs: value }, kept)).toBe(false);
            }
        );

        it('changes nothing for a field without the flag', () => {
            expect(shown({ instances: ['Films'], music_dirs: ['/art'] })).toBe(false);
        });
    });
});
