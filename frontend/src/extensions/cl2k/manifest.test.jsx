import manifest from './manifest.jsx';

const rowAction = manifest.capabilities['unmatchedAssets.rowAction'];

describe('CL2K row action on the Unmatched page', () => {
    it('opens a collection in the maker by its TMDB collection id', () => {
        const action = rowAction({
            _type: 'collection',
            title: 'John Wick Collection',
            year: 2014,
            tmdb_id: null,
            tmdb_collection_id: 404609,
        });
        expect(action.to).toBe(
            '/poster/cl2k-maker?tmdb_id=404609&type=collection&title=John+Wick+Collection&year=2014'
        );
    });

    it('gives a collection with no TMDB collection no action', () => {
        const item = { _type: 'collection', title: 'Kids', tmdb_id: null };
        expect(rowAction({ ...item, tmdb_collection_id: null })).toBeNull();
    });

    it('opens a movie by its own tmdb id', () => {
        const action = rowAction({ _type: 'movie', title: 'Alien', year: 1979, tmdb_id: 348 });
        expect(action.to).toBe('/poster/cl2k-maker?tmdb_id=348&type=movie&title=Alien&year=1979');
    });
});
