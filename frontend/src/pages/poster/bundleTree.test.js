import { attributeStale, isBloat, variantSource } from './bundleTree.js';

const bundle = (path, title, year) => ({ bundle_path: path, rating_key: null, title, year });
const staleFolder = name => ({ rating_key: null, plex_title: '', plex_year: null, name });

describe('attributeStale by title and year', () => {
    it.each([
        ['two Japanese titles', '千と千尋の神隠し', 'メトロポリス'],
        ['kana that differ by a voicing mark', 'ガメラ', 'カメラ'],
        ['Hindi titles that differ by a vowel sign', 'कल', 'काल'],
    ])('keeps %s of one year apart', (_label, first, second) => {
        const { staleByBundle, unmatchedStale } = attributeStale(
            [staleFolder(`${first} (2001) {tmdb-1}`), staleFolder(`${second} (2001) {tmdb-2}`)],
            [bundle('/first', first, 2001), bundle('/second', second, 2001)]
        );
        expect([...staleByBundle]).toEqual([
            ['/first', 1],
            ['/second', 1],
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

    it('matches a title whose emoji differs only by its variation selector', () => {
        const { staleByBundle, unmatchedStale } = attributeStale(
            [staleFolder('I \u2764\uFE0F NY (2011) {tmdb-7}')],
            [bundle('/ny', 'I \u2764 NY', 2011)]
        );
        expect([...staleByBundle]).toEqual([['/ny', 1]]);
        expect(unmatchedStale).toEqual([]);
    });

    it.each([
        ['punctuation', '!!!', '?'],
        ['emoji', '❤️', '☀️'],
        ['an accent, which NFKD turns into a lone mark', '\u00B4', '\u0384'],
    ])('leaves a title of only %s unattributed', (_label, folderTitle, plexTitle) => {
        const stale = staleFolder(`${folderTitle} (2011)`);
        const { staleByBundle, unmatchedStale } = attributeStale(
            [stale],
            [bundle('/other', plexTitle, 2011)]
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

    it('reads the source from cls, then the raw variant, then its path, else uploads', () => {
        expect(variantSource({ cls: { source: 'plex' }, source: 'uploads' })).toBe('plex');
        expect(variantSource({ source: 'plex' })).toBe('plex');
        expect(variantSource({ path: '/m/x.bundle/Contents/_combined/posters/a' })).toBe('plex');
        expect(variantSource({})).toBe('uploads');
    });
});
