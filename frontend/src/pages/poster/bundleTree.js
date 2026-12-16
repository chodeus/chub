// Title+year keys: the cached rating_key drifts when Plex re-matches an item.
const normTitle = t => (t || '').toLowerCase().replace(/[^a-z0-9]/g, '');
export const titleYearKey = (title, year) => `${normTitle(title)}|${year ?? ''}`;
// Parse "Show Name (2019) {tvdb-123} Remastered" → { title: 'Show Name', year: 2019 }.
export const parseFolderTitleYear = name => {
    const noId = (name || '')
        .replace(/\s*[{[](?:tmdb|tvdb|imdb)[^}\]]*[}\]].*$/i, '')
        .replace(/(?:\s*(?:\{[^}]*\}|\[[^\]]*\]))+\s*$/, '');
    const ym = noId.match(/\((\d{4})\)\s*$/);
    const year = ym ? Number(ym[1]) : null;
    const title = noId.replace(/\s*\(\d{4}\)\s*$/, '').trim();
    return { title, year };
};

// Level, season, episode and label without a second API call: Plex keeps art under
// `<bundle>/Uploads/` or `<bundle>/Contents/`, and a TV path names `seasons/N/episodes/M/`.
const classifyVariant = variant => {
    const rel = (variant.path || '').split('.bundle/')[1] || '';
    const source = variant.source || (rel.startsWith('Contents/') ? 'plex' : 'uploads');
    // strip the source prefix so path-matching below is stable
    const body = rel.replace(/^Uploads\//, '').replace(/^Contents\//, '');

    // Category from the top-level folder. Background art / banners can be set
    // per-season too, so the season segment isn't unique to posters/.
    const category =
        body.startsWith('art/') || body.startsWith('Art/')
            ? 'Background art'
            : body.startsWith('banners/') || body.startsWith('Banners/')
              ? 'Banner'
              : 'Poster';

    // Match the season/episode segment wherever it sits (posters/, art/, banners/), so
    // per-season art and banners nest under their season instead of on the show node.
    const se = body.match(/seasons\/(\d+)\/episodes\/(\d+)/);
    if (se) {
        return {
            source,
            level: 'episode',
            season: Number(se[1]),
            episode: Number(se[2]),
            context: `S${String(se[1]).padStart(2, '0')} · E${String(se[2]).padStart(2, '0')}`,
        };
    }
    const s = body.match(/seasons\/(\d+)\//);
    if (s) {
        const n = Number(s[1]);
        return {
            source,
            level: 'season',
            season: n,
            context: category === 'Poster' ? `Season ${n}` : `Season ${n} · ${category}`,
        };
    }
    if (category === 'Background art') {
        return { source, level: 'show', context: 'Background art' };
    }
    if (category === 'Banner') {
        return { source, level: 'show', context: 'Banner' };
    }
    return { source, level: 'show', context: 'Show poster' };
};

// Build a tree for a bundle: { show: [], seasons: Map(N -> { posters: [], episodes: Map(M -> { thumbs: [] }) }) }
export const buildBundleTree = bundle => {
    const tree = { show: [], seasons: new Map() };
    for (const raw of bundle.variants || []) {
        const cls = classifyVariant(raw);
        const v = { ...raw, cls };
        if (cls.level === 'show') tree.show.push(v);
        else if (cls.level === 'season') {
            if (!tree.seasons.has(cls.season))
                tree.seasons.set(cls.season, { n: cls.season, posters: [], episodes: new Map() });
            tree.seasons.get(cls.season).posters.push(v);
        } else if (cls.level === 'episode') {
            if (!tree.seasons.has(cls.season))
                tree.seasons.set(cls.season, { n: cls.season, posters: [], episodes: new Map() });
            const season = tree.seasons.get(cls.season);
            if (!season.episodes.has(cls.episode))
                season.episodes.set(cls.episode, { n: cls.episode, thumbs: [] });
            season.episodes.get(cls.episode).thumbs.push(v);
        }
    }
    return tree;
};
