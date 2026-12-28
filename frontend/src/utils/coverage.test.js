import { percentComplete } from './coverage.js';

const percentOf = (total, unmatched) =>
    percentComplete({ total, percent_complete: ((total - unmatched) / total) * 100 });

describe('percentComplete', () => {
    it('is null when there are no items', () => {
        expect(percentComplete({ total: 0, percent_complete: 0 })).toBeNull();
        expect(percentComplete({})).toBeNull();
    });

    it('reads 100 only when every item is complete', () => {
        expect(percentOf(2465, 0)).toBe('100.0');
        expect(percentOf(2465, 1)).toBe('99.9');
    });

    it('rounds to one decimal, and a total with nothing complete reads 0', () => {
        expect(percentOf(3, 1)).toBe('66.7');
        expect(percentOf(2, 2)).toBe('0.0');
    });
});
