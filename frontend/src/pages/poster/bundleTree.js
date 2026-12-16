// Title+year keys: the cached rating_key drifts when Plex re-matches an item.
// NFKD splits "é" into "e" and a mark. Only a Latin letter's marks and glyph-picking variation
// selectors go: kana voicing marks and Indic vowel signs tell titles apart.
const normTitle = t =>
    (t || '')
        .normalize('NFKD')
        .replace(/\p{Variation_Selector}/gu, '')
        .replace(/(\p{Script=Latin})\p{M}+/gu, '$1')
        .toLowerCase()
        .replace(/[^\p{L}\p{N}\p{M}]/gu, '');
// null when no letter or digit is left: such keys would all collide.
export const titleYearKey = (title, year) => {
    const norm = normTitle(title);
    return /[\p{L}\p{N}]/u.test(norm) ? `${norm}|${year ?? ''}` : null;
};
// A tree variant carries its source in cls; a raw one is classified the same way.
export const variantSource = v => (v.cls || classifyVariant(v)).source;
export const isBloat = v => !v.active && variantSource(v) !== 'plex';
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

// Count stale entries per bundle: rating_key first, then Plex title+year, then the
// folder's parsed title+year. Entries matching no bundle come back as unmatchedStale.
export const attributeStale = (staleItems, bundles) => {
    const counts = new Map();
    const unmatched = [];
    if (!staleItems.length) return { staleByBundle: counts, unmatchedStale: unmatched };
    const byRk = new Map();
    const byTY = new Map();
    for (const b of bundles) {
        // Unanchored bundles share rating_key null and title "" — indexing
        // them would attribute stale folders to an arbitrary one of them.
        if (b.rating_key != null) byRk.set(String(b.rating_key), b);
        const key = titleYearKey(b.title, b.year);
        if (key) byTY.set(key, b);
    }
    for (const s of staleItems) {
        let b = s.rating_key != null ? byRk.get(String(s.rating_key)) : null;
        if (!b) b = byTY.get(titleYearKey(s.plex_title, s.plex_year));
        if (!b) {
            const { title, year } = parseFolderTitleYear(
                s.canonical_folder || s.canonical || s.name
            );
            b = byTY.get(titleYearKey(title, year));
        }
        if (b) counts.set(b.bundle_path, (counts.get(b.bundle_path) || 0) + 1);
        else unmatched.push(s);
    }
    return { staleByBundle: counts, unmatchedStale: unmatched };
};

// The selected node's bundle, variants and breadcrumb; null when nothing is selected or its show is
// gone. A season or episode that is gone keeps its breadcrumb with no variants.
export const detailFor = (selected, bundles, bundleTrees) => {
    if (!selected) return null;
    const bundle = bundles.find(b => b.bundle_path === selected.bundlePath);
    if (!bundle) return null;
    const tree = bundleTrees.get(bundle.bundle_path);
    if (!tree) return null;
    // A crumb with a `node` selects it on click; the current level has none.
    const showCrumb = { key: 'show', label: bundle.title };
    const upToShow = { ...showCrumb, node: { kind: 'show', bundlePath: bundle.bundle_path } };
    const seasonCrumb = { key: 'season', label: `Season ${selected.season}` };
    if (selected.kind === 'show') {
        const variants = tree.show;
        return { bundle, variants, breadcrumb: [showCrumb] };
    }
    if (selected.kind === 'season') {
        const season = tree.seasons.get(selected.season);
        return {
            bundle,
            variants: season?.posters || [],
            breadcrumb: [upToShow, seasonCrumb],
        };
    }
    if (selected.kind === 'episode') {
        const season = tree.seasons.get(selected.season);
        const ep = season?.episodes.get(selected.episode);
        const node = {
            kind: 'season',
            bundlePath: bundle.bundle_path,
            season: selected.season,
        };
        return {
            bundle,
            variants: ep?.thumbs || [],
            breadcrumb: [
                upToShow,
                { ...seasonCrumb, node },
                { key: 'episode', label: `Episode ${selected.episode}` },
            ],
        };
    }
    return null;
};

// The right pane's counts for `detail`; all zero when nothing is selected.
export const detailCounts = (detail, selected, bundleTrees, staleByBundle) => {
    const bloatInDetail = detail ? detail.variants.filter(isBloat).length : 0;
    const plexInDetail = detail
        ? detail.variants.filter(v => variantSource(v) === 'plex').length
        : 0;
    const activeInDetail = detail ? detail.variants.filter(v => v.active).length : 0;
    // Stale duplicates are a property of the whole media item, not a single
    // node — surface the bundle's count on any node within it.
    const staleInDetail = detail ? staleByBundle.get(detail.bundle.bundle_path) || 0 : 0;
    const reclaimableBytes = detail
        ? detail.variants.filter(isBloat).reduce((s, v) => s + (v.size || 0), 0)
        : 0;
    // Subtree bloat: every bloat variant in the bundle's tree, so a selected show can
    // show its own count apart from the whole subtree's.
    const subtreeBloat =
        detail && selected?.kind === 'show'
            ? (() => {
                  const tree = bundleTrees.get(detail.bundle.bundle_path);
                  if (!tree) return 0;
                  return (tree.show || [])
                      .concat(
                          [...(tree.seasons.values() || [])].flatMap(s =>
                              s.posters.concat([...s.episodes.values()].flatMap(e => e.thumbs))
                          )
                      )
                      .filter(isBloat).length;
              })()
            : 0;
    return {
        bloatInDetail,
        plexInDetail,
        activeInDetail,
        staleInDetail,
        reclaimableBytes,
        subtreeBloat,
    };
};
