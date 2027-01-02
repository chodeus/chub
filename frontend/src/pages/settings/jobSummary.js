import { countOf, formatBytes, humanize } from '../../utils/tools.js';

const isObject = value => value != null && typeof value === 'object' && !Array.isArray(value);
const objectOf = value => (isObject(value) ? value : {});
const listOf = value => (Array.isArray(value) ? value.filter(isObject) : []);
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

const withYear = ({ title, year }) => (title && year ? `${title} (${year})` : title || '');

const pad = n => String(n).padStart(2, '0');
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
    const names = [objectOf(artist).name, objectOf(album).title].filter(Boolean);
    return { app: 'Lidarr', kind: album ? 'album' : 'artist', title: names.join(' – ') };
};

/** The title of the item a later upload is for. */
const uploadTitle = payload => withYear(listOf(payload.media_items)[0] || {});

const ADDED_EVENTS = ['MovieAdded', 'SeriesAdd', 'ArtistAdd'];

const distinct = (files, key) => [...new Set(textsOf(files.map(file => file[key])))].join(', ');

const importedFiles = ({ movieFile, episodeFile, episodeFiles, trackFiles }) =>
    listOf([movieFile, episodeFile, ...listOf(episodeFiles), ...listOf(trackFiles)]);

/** What the *arr did: "Radarr imported an upgrade of the movie: WEBDL-2160p → Remux-2160p". */
const webhookAction = webhook => {
    const { app, kind } = webhookItem(webhook);
    const sender = webhook.instanceName || app;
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
    const size = files.reduce((sum, file) => sum + (Number(file.size) || 0), 0);
    const parts = [
        files.length > 1 && countOf(files.length, 'file'),
        distinct(files, 'quality'),
        distinct(files, 'releaseGroup'),
        size > 0 && formatBytes(size),
        webhook.downloadClient,
    ];
    return parts.filter(Boolean).join(' · ');
};

const webhookSummary = ({ payload }) => {
    const webhook = objectOf(payload.webhook_data);
    const { title } = webhookItem(webhook);
    if (!title) return {};
    return {
        title,
        lines: [webhookAction(webhook), fileLine(webhook)],
    };
};

const posterRenameSummary = ({ payload }) => ({
    title: uploadTitle(payload),
    lines: ['Puts the images of an earlier import in Plex again'],
});

const SUMMARIES = {
    webhook: webhookSummary,
    poster_rename: posterRenameSummary,
};

const messageOnly = ({ result }) => ({ lines: [result.message] });

/** Lines without repeats and without what a job did not have. */
const linesOf = lines => [...new Set(textsOf(lines))].filter(Boolean);

/** A job in words: a title and lines. */
export const summarizeJob = job => {
    const payload = objectOf(parseColumn(job.payload));
    const result = objectOf(parseColumn(job.result));
    const summary = (SUMMARIES[typeOf(job)] || messageOnly)({ payload, result });
    const skipped = (result.disabled || result.deferred) && result.message;
    return {
        title: summary.title || jobName(job),
        lines: linesOf([skipped, ...(summary.lines || [])]),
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
