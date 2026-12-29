import { describe, expect, it } from 'vitest';
import { adaptModuleSchema } from './schemaAdapter.js';

describe('adaptModuleSchema', () => {
    it('leaves out a field another page sets, and keeps the rest', () => {
        const list = { type: 'array', items: { type: 'string' } };
        const module = adaptModuleSchema('unmatched_assets', {
            properties: { ignore_titles: list, hidden_types: list },
        });

        expect(module.fields.map(field => field.key)).toEqual(['ignore_titles']);
    });
});
