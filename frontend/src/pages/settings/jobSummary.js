import { countOf, formatBytes, humanize } from '../../utils/tools.js';
import { formatSeconds } from './jobTime.js';

const isObject = value => value != null && typeof value === 'object' && !Array.isArray(value);
const objectOf = value => (isObject(value) ? value : {});
const listOf = value => (Array.isArray(value) ? value.filter(isObject) : []);
/** A sender's value as text; '' for a list or object, which would stop the page. */
const textOf = value => (['string', 'number'].includes(typeof value) ? String(value) : '');
const textsOf = value => (Array.isArray(value) ? value.filter(v => typeof v === 'string') : []);

/** A job column that holds JSON, parsed; the column itself when it is not JSON. */
export const parseColumn = raw => {
    try {
        return typeof raw === 'string' ? JSON.parse(raw) : raw;
    } catch {
        return raw;
    }
};

const typeOf = job => job.job_type || job.type;

/** The module a job ran, or its job type, as a name. */
export const jobName = job => humanize(job.module_name || typeOf(job)) || '-';

/** What started a job, without the detail after the colon of "scheduled:upgradinatorr_profiles". */
export const triggerOf = job => String(job.trigger || 'manual').split(':')[0];

/** "Long Winter (2016)"; an *arr app sends year 0 when it knows none. */
const withYear = ({ title, year }) =>
    textOf(title) && textOf(year || '') ? `${title} (${year})` : textOf(title);

const pad = n => textOf(n).padStart(2, '0');
const episodeCode = ({ seasonNumber, episodeNumber }) =>
    `S${pad(seasonNumber)}E${pad(episodeNumber)}`;

/** An import's episodes: "S01E04" for one, "2 episodes" for more, '' for none. */
const episodesOf = webhook => {
    const episodes = listOf(webhook.episodes);
    if (episodes.length > 1) return countOf(episodes.length, 'episode');
    return episodes.map(episodeCode).join('');
};

/** The item a webhook names, and the app and kind to call it by. */
const webhookItem = webhook => {
    const { movie, series, artist, album } = webhook;
    if (movie) return { app: 'Radarr', kind: 'movie', title: withYear(movie) };
    if (series) return { app: 'Sonarr', kind: 'show', title: withYear(series) };
    const title = ofArtist(objectOf(artist).name, objectOf(album).title);
    return { app: 'Lidarr', kind: album ? 'album' : 'artist', title };
};

const ofArtist = (artist, title) => [artist, title].map(textOf).filter(Boolean).join(' – ');

/** The title of the item a later upload is for; an album's year is its artist's. */
const uploadTitle = payload => {
    const item = listOf(payload.media_items)[0] || {};
    return item.parent_title ? ofArtist(item.parent_title, item.title) : withYear(item);
};

const ADDED_EVENTS = ['MovieAdded', 'SeriesAdd', 'ArtistAdd'];

const distinct = (files, key) => [...new Set(textsOf(files.map(file => file[key])))].join(', ');

const importedFiles = ({ movieFile, episodeFile, episodeFiles, trackFiles }) =>
    listOf([movieFile, episodeFile, ...listOf(episodeFiles), ...listOf(trackFiles)]);

/** What the *arr did: "Radarr imported an upgrade of the movie: WEBDL-2160p → Remux-2160p". */
const webhookAction = webhook => {
    const { app, kind } = webhookItem(webhook);
    const sender = textOf(webhook.instanceName) || app;
    if (ADDED_EVENTS.includes(webhook.eventType)) return `${sender} added the ${kind}`;
    const episodes = listOf(webhook.episodes);
    const titles = episodes.length === 1 ? textsOf([episodes[0].title]) : [];
    const what = [episodesOf(webhook), ...titles].join(' ').trim() || `the ${kind}`;
    if (!webhook.isUpgrade) return `${sender} imported ${what}`;
    const before = distinct(listOf(webhook.deletedFiles), 'quality');
    const after = distinct(importedFiles(webhook), 'quality');
    const change = before && after ? `: ${before} → ${after}` : '';
    return `${sender} imported an upgrade of ${what}${change}`;
};

/** The imported file: "Remux-2160p · GROUP · 50.3 GB · SABnzbd". */
const fileLine = webhook => {
    const files = importedFiles(webhook);
    const size = files.reduce((sum, file) => sum + (Number(textOf(file.size)) || 0), 0);
    const parts = [
        files.length > 1 && countOf(files.length, 'file'),
        distinct(files, 'quality'),
        distinct(files, 'releaseGroup'),
        size > 0 && formatBytes(size),
        textOf(webhook.downloadClient),
    ];
    return parts.filter(Boolean).join(' · ');
};

const webhookSummary = ({ payload }) => {
    const webhook = objectOf(payload.webhook_data);
    const { title } = webhookItem(webhook);
    return title ? { title, about: [webhookAction(webhook), fileLine(webhook)] } : {};
};

const posterRenameSummary = ({ payload }) => ({
    title: uploadTitle(payload),
    about: ['Another try for the images of an earlier webhook'],
});

const mediaSyncSummary = ({ data: { synced, attempted } }) => {
    if (attempted == null) return {};
    const text = `Synced ${synced} of ${countOf(attempted, '*arr instance')}`;
    return synced < attempted ? { warnings: [text] } : { lines: [text] };
};

const SYNCED = { arr: '*arr instances', plex: 'Plex libraries', collections: 'Plex collections' };

const cacheRefreshSummary = ({ result, data }) => {
    const results = objectOf(data.results);
    const kinds = Object.entries(SYNCED);
    const failed = ({ success }) => success === false;
    const groups = kinds.map(([key, heading]) => ({
        heading,
        lines: listOf(results[key])
            .filter(sync => !failed(sync))
            .map(
                ({ instance_name: name, items_processed: items, duration }) =>
                    `${name}: ${countOf(items ?? 0, 'item')} in ${formatSeconds(duration)}`
            ),
    }));
    const warnings = kinds.flatMap(([key, heading]) =>
        listOf(results[key])
            .filter(sync => failed(sync) || sync.error_message)
            .map(sync => `${sync.instance_name} (${heading}): ${sync.error_message || 'failed'}`)
    );
    return { lines: [result.message], groups, warnings };
};

const metadataScanSummary = ({ data }) => {
    const stats = objectOf(data.stats);
    const cache = objectOf(data.transcoder);
    const read = stats.bundle_count
        ? [
              `Read ${countOf(stats.variant_count, 'image')} of ${countOf(stats.bundle_count, 'item')}`,
              `Found ${countOf(stats.bloat_count, 'bloat image')} (${formatBytes(stats.bloat_size)})`,
          ]
        : [stats.bundle_count === 0 && 'Read no Plex images'];
    const cached =
        cache.count != null &&
        `Plex's photo cache: ${countOf(cache.count, 'file')} (${formatBytes(cache.size_bytes)})`;
    return { lines: [...read, cached] };
};

const assetsScanSummary = ({ data }) => {
    const { stale_count: stale, orphan_count: orphans } = objectOf(data.stats);
    if (stale == null) return {};
    return {
        lines: [
            `Found ${countOf(stale, 'stale duplicate')}`,
            orphans == null
                ? 'Orphaned assets were not checked'
                : `Found ${countOf(orphans, 'orphaned asset')}`,
        ],
    };
};

const labelSyncSummary = ({ payload, data }) => ({
    about: [
        `From ${payload.source_instance} to Plex server ${payload.plex_instance}`,
        payload.dry_run && 'Dry run: no labels were changed',
    ],
    lines: [
        data.total != null &&
            `${countOf(data.total, 'item')} checked, ${data.changed} with label changes`,
    ],
});

const moduleRunSummary = ({ result, data }) => ({ about: [data.cancelled && result.message] });

const SUMMARIES = {
    webhook: webhookSummary,
    poster_rename: posterRenameSummary,
    media_sync: mediaSyncSummary,
    cache_refresh: cacheRefreshSummary,
    plex_metadata_scan: metadataScanSummary,
    kometa_assets_scan: assetsScanSummary,
    labelarr_bulk_sync: labelSyncSummary,
    module_run: moduleRunSummary,
};

/** `columns` in words; nothing when an older version stored them in another shape. */
const readSummary = (type, columns) => {
    try {
        return SUMMARIES[type]?.(columns) ?? {};
    } catch {
        return {};
    }
};

/** Lines without repeats and without what a job did not have. */
const linesOf = lines => [...new Set(textsOf(lines))].filter(Boolean);

/** Groups with text; two instances of one name can have the same one, so each key has its place. */
const groupsOf = groups =>
    listOf(groups)
        .map(({ heading, lines }, place) => ({
            key: `${place} ${textOf(heading)}`,
            heading: textOf(heading),
            text: textsOf(lines).join('\n'),
        }))
        .filter(({ text }) => text);

/** A job in words: a title, lines, headed groups of lines, and warnings. */
export const summarizeJob = job => {
    const payload = objectOf(parseColumn(job.payload));
    const result = objectOf(parseColumn(job.result));
    const data = objectOf(result.data);
    const summary = readSummary(typeOf(job), { payload, result, data });
    const did = linesOf([...textsOf(summary.lines), ...textsOf(data.notes)]);
    const warnings = linesOf([...textsOf(summary.warnings), ...textsOf(data.warnings)]);
    const groups = groupsOf([...listOf(summary.groups), ...listOf(data.report)]);
    // A module it runs as a step has a dry run setting of its own.
    const dry =
        data.dry_run &&
        `Dry run: ${humanize(data.module)} made no changes, this is what it would do`;
    // The job's own message stands in for a result that has no words of its own.
    const told = did.length + groups.length + warnings.length > 0;
    return {
        title: summary.title || jobName(job),
        lines: linesOf([...textsOf(summary.about), dry, ...did, !told && result.message]),
        groups,
        warnings,
    };
};

/** The item a job was for, for its row: "Long Winter (2016) S05E01"; '' for a job about no single item. */
export const jobSubject = job => {
    const type = typeOf(job);
    if (type !== 'webhook' && type !== 'poster_rename') return '';
    const payload = objectOf(parseColumn(job.payload));
    if (type === 'poster_rename') return uploadTitle(payload);
    const webhook = objectOf(payload.webhook_data);
    return `${webhookItem(webhook).title} ${episodesOf(webhook)}`.trim();
};
