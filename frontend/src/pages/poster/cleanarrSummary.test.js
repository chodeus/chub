import { cleanupSummary } from './cleanarrSummary.js';

const pass = (count, size_human, mode = '') => ({ count, size_human, mode });

describe('cleanupSummary', () => {
    it.each([
        [
            'a Remove with Overlays only on',
            {
                mode: 'remove',
                bloat: { ...pass(10, '3.3 MB'), ignored_non_overlay: 2073 },
                stale: pass(0, '0.0 B'),
                orphan: pass(0, '0.0 B'),
            },
            'Removed 10 bloat images (3.3 MB). Skipped 2,073 bloat images without the Kometa overlay tag (Overlays only is on).',
        ],
        [
            'a Move of one stale copy and two orphans',
            {
                mode: 'nothing',
                bloat: { ...pass(0, '0.0 B'), ignored_non_overlay: 0 },
                stale: pass(1, '5.0 KB', 'move'),
                orphan: pass(2, '1.0 MB', 'move'),
            },
            'Moved 1 stale duplicate (5.0 KB). Moved 2 orphaned assets (1.0 MB).',
        ],
        [
            'a Restore',
            { mode: 'restore', bloat: pass(3, '1.0 MB'), stale: pass(0, ''), orphan: pass(0, '') },
            'Restored 3 bloat images (1.0 MB).',
        ],
        [
            'a run whose stale and orphan checks could not run',
            {
                mode: 'remove',
                bloat: pass(0, '0.0 B'),
                stale: { ...pass(0, '0.0 B', 'remove'), skipped: true },
                orphan: { ...pass(0, '0.0 B', 'remove'), skipped: true },
            },
            'Skipped the stale-duplicate check (see the log). Skipped the orphan check (see the log).',
        ],
        [
            'a run that acted on nothing',
            { mode: 'remove', bloat: pass(0, '0.0 B'), stale: pass(0, ''), orphan: pass(0, '') },
            '',
        ],
    ])('%s', (_, result, text) => {
        expect(cleanupSummary(result)).toBe(text);
    });
});
