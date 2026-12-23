/** The MusicBrainz page of an artist or album row; an album's id is that of its release group. */
export const musicBrainzUrl = item =>
    `https://musicbrainz.org/${item.asset_type === 'album' ? 'release-group' : 'artist'}/${item.musicbrainz_id}`;
