import { attributeStale, isBloat, variantSource } from './bundleTree.js';

const bundle = (path, title, year) => ({ bundle_path: path, rating_key: null, title, year });
const staleFolder = name => ({ rating_key: null, plex_title: '', plex_year: null, name });

describe('attributeStale by title and year', () => {
    it('keeps two non-Latin titles of one year apart', () => {
        const { staleByBundle, unmatchedStale } = attributeStale(
            [
                staleFolder('千と千尋の神隠し (2001) {tmdb-129}'),
                staleFolder('メトロポリス (2001) {tmdb-9606}'),
            ],
            [
                bundle('/spirited', '千と千尋の神隠し', 2001),
                bundle('/metropolis', 'メトロポリス', 2001),
            ]
        );
        expect([...staleByBundle]).toEqual([
            ['/spirited', 1],
            ['/metropolis', 1],
        ]);
        expect(unmatchedStale).toEqual([]);
    });

    it('matches an accented Plex title to its unaccented folder', () => {
        const { staleByBundle, unmatchedStale } = attributeStale(
            [staleFolder('Amelie (2001) {tmdb-194}')],
            [bundle('/amelie', 'Amélie', 2001)]
        );
        expect([...staleByBundle]).toEqual([['/amelie', 1]]);
        expect(unmatchedStale).toEqual([]);
    });

    it('leaves a title with no letter or digit unattributed', () => {
        const stale = staleFolder('!!! (2011)');
        const { staleByBundle, unmatchedStale } = attributeStale(
            [stale],
            [bundle('/question', '?', 2011)]
        );
        expect([...staleByBundle]).toEqual([]);
        expect(unmatchedStale).toEqual([stale]);
    });
});

describe('variant source and bloat', () => {
    it.each([
        ['an inactive upload', { active: false, cls: { source: 'uploads' } }, true],
        ['the active upload', { active: true, cls: { source: 'uploads' } }, false],
        ["Plex's own art", { active: false, cls: { source: 'plex' } }, false],
        ["the API's raw Plex variant", { active: false, source: 'plex' }, false],
        ['a raw variant with no source', { active: false }, true],
    ])('%s', (_label, variant, bloat) => {
        expect(isBloat(variant)).toBe(bloat);
    });

    it('reads the source from cls, then the raw variant, else uploads', () => {
        expect(variantSource({ cls: { source: 'plex' }, source: 'uploads' })).toBe('plex');
        expect(variantSource({ source: 'plex' })).toBe('plex');
        expect(variantSource({})).toBe('uploads');
    });
});
