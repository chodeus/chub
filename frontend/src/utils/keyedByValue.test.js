import { describe, expect, it } from 'vitest';

import { keyedByValue } from './keyedByValue.js';

describe('keyedByValue', () => {
    it('keeps every item, in order, with its index and a key unique to it', () => {
        const items = ['#FF0000', '#00FF00', '#FF0000', '#FF0000#1'];
        const keyed = keyedByValue(items, c => c);
        expect(keyed.map(k => k.key)).toEqual([
            '#FF0000#1',
            '#00FF00#1',
            '#FF0000#2',
            '#FF0000#1#1',
        ]);
        expect(keyed.map(k => [k.item, k.index])).toEqual(items.map((c, i) => [c, i]));
    });

    it('keys an item by the value it is given, so a key follows its item', () => {
        const before = keyedByValue([{ name: 'a' }, { name: 'b' }], h => h.name);
        const after = keyedByValue([{ name: 'b' }, { name: 'a' }], h => h.name);
        expect(after.map(k => [k.item.name, k.key])).toEqual(
            before.map(k => [k.item.name, k.key]).reverse()
        );
    });
});
