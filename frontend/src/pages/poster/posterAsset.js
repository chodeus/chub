// Subtle checkerboard so transparent additional-artwork (logos, square art,
// backgrounds) reads clearly instead of blending into a flat dark panel.
export const TRANSPARENCY_BG = {
    backgroundColor: '#14121f',
    backgroundImage:
        'linear-gradient(45deg,#262238 25%,transparent 25%),' +
        'linear-gradient(-45deg,#262238 25%,transparent 25%),' +
        'linear-gradient(45deg,transparent 75%,#262238 75%),' +
        'linear-gradient(-45deg,transparent 75%,#262238 75%)',
    backgroundSize: '18px 18px',
    backgroundPosition: '0 0,0 9px,9px -9px,-9px 0',
};

export const isArtworkType = imageType => !!imageType && imageType !== 'poster';

/** "S04" for a season poster, null for anything else. */
export const seasonTag = item =>
    item.season_number != null ? `S${String(item.season_number).padStart(2, '0')}` : null;

/** The last folder of a poster's path, which names its drive. */
export const driveName = item =>
    item.folder ? item.folder.replace(/\/$/, '').split('/').pop() : '';

export const fileName = item => (item.file ? item.file.replace(/\\/g, '/').split('/').pop() : '');
