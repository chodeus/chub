// web/static/js/settings/settings_schema.js
import {
    withExtensionSettingsSchema,
    withExtensionSettingsModules,
} from '../../extensions/index.js';

// Apply-method gates: show a field only where that method reads it (unset = kometa).
const KOMETA_ONLY = { field: 'apply_method', condition: 'not_equals', value: 'plex' };
const PLEX_ONLY = { field: 'apply_method', condition: 'equals', value: 'plex' };
// A move deletes the source file, so only then must CHUB be able to write the source folders.
const MOVE_ONLY = { field: 'action_type', condition: 'equals', value: 'move' };
const NO_BORDER_PASS = { field: 'run_border_replacerr', condition: 'not_equals', value: true };

// Shared by every module that opens an ARR's files itself
const PATH_MAPPING_FIELD = {
    key: 'path_mapping',
    label: 'Path mapping',
    type: 'object_array',
    displayType: 'path_mapping',
    alwaysExpanded: true,
    description:
        'Map ARR container paths to CHUB-accessible paths for filesystem scanning. Only needed if containers use different volume mount points. Leave empty if all containers share the same media mounts.',
    fields: [
        {
            key: 'arr_path',
            label: 'ARR Path Prefix',
            type: 'text',
            required: true,
            placeholder: 'e.g. /data',
            description: 'Path prefix as seen inside the ARR container (e.g. /data).',
        },
        {
            key: 'local_path',
            label: 'CHUB Path Prefix',
            type: 'text',
            required: true,
            placeholder: 'e.g. /media',
            description: 'Equivalent path as seen inside the CHUB container (e.g. /media).',
        },
    ],
};

const CORE_SETTINGS_SCHEMA = [
    {
        key: 'tmdb',
        label: 'TMDB',
        fields: [
            {
                key: 'apikey',
                label: 'API Key',
                type: 'password',
                required: false,
                placeholder: 'TMDB v3 API key',
                description:
                    'TMDB v3 API key. Get one free at themoviedb.org/settings/api. When set, Chub resolves missing TMDB IDs for unmatched assets, links unmatched movie collections to the TMDB collection of the same name, matches movie collections in a Plex library that is not in English by their English name, and improves poster matching across the app.',
            },
            {
                key: 'cache_expiration',
                label: 'Cache Expiration (days)',
                type: 'number',
                required: false,
                description:
                    'How long to cache external→TMDB ID lookups before re-querying. TMDB enforces ~50 req/s and per-day quotas, so this cache keeps repeat syncs from burning API budget. Default 60.',
            },
        ],
    },
    {
        key: 'fanart',
        label: 'fanart.tv',
        fields: [
            {
                key: 'client_key',
                label: 'Personal API Key',
                type: 'password',
                required: false,
                placeholder: 'fanart.tv personal API key',
                description:
                    'Your personal fanart.tv API key. Required to use fanart.tv for logos + backgrounds in Asset Renamerr and music art in Poster Renamerr — a personal key authenticates on its own, so it is all CHUB needs. It also cuts the delay for newly-added artwork from 7 days to 2 (immediate for VIP accounts). Get one free at fanart.tv/get-an-api-key (Personal API Keys).',
            },
            {
                key: 'cache_expiration',
                label: 'Cache Expiration (days)',
                type: 'number',
                required: false,
                description:
                    'How long to cache answers from fanart.tv before re-querying. fanart.tv asks that apps make no more requests than necessary, so this cache keeps repeat runs from re-hitting their servers. Default 2 — matching the personal key’s own 2-day delay for newly-added art, so a shorter window cannot surface anything newer anyway.',
            },
        ],
    },
    {
        key: 'audiodb',
        label: 'TheAudioDB',
        fields: [
            {
                key: 'client_key',
                label: 'API Key',
                type: 'password',
                required: false,
                placeholder: 'TheAudioDB API key',
                description:
                    'Your TheAudioDB API key. Their API guide says which key to use: theaudiodb.com/free_music_api. Needed only for artist and album pictures and artist backgrounds from TheAudioDB. CHUB asks it for at most 30 items a minute, the limit of a free key.',
            },
        ],
    },
    {
        key: 'sync_gdrive',
        label: 'Sync Gdrive',
        fields: [
            // ─── Authentication ────────────────────────────────────────
            {
                // Not a config key — read-only copy, shown on the server's own
                // uses_shared_rclone_client_id verdict, not the form's values.
                key: 'shared_client_id_notice',
                type: 'notice',
                variant: 'warning',
                section: 'Authentication',
                label: "Using rclone's shared Google Drive credentials",
                conditional: {
                    field: 'gdrive_sa_location',
                    condition: 'api_flag',
                    api_lookup: 'gdrive_credentials',
                    value: 'shared_client_id',
                },
                description:
                    'CHUB has no service-account keyfile it can read and no Client ID of ' +
                    'your own, so rclone falls back to the client_id built into every rclone ' +
                    'install. rclone is RETIRING that ' +
                    'client during 2026, after which syncs stop working — and until then it ' +
                    'shares a single 10 requests/sec Google quota with every other rclone user, ' +
                    'which throttles large syncs. Point Service Account Location below at a ' +
                    'readable keyfile — if it is already set, that path is what is wrong. ' +
                    'Clearing it reveals the Client ID fields instead.',
                link: 'https://rclone.org/drive/#making-your-own-client-id',
                link_label: 'How to create your own client ID',
            },
            {
                key: 'client_id',
                label: 'Client ID',
                type: 'password',
                section: 'Authentication',
                required: false,
                placeholder: 'Place Client ID Here',
                conditional: {
                    field: 'gdrive_sa_location',
                    condition: 'is_empty',
                },
                description:
                    'OAuth client ID. Used only when there is no readable service-account keyfile.',
            },
            {
                key: 'client_secret',
                label: 'Client Secret',
                type: 'password',
                section: 'Authentication',
                required: false,
                conditional: {
                    field: 'gdrive_sa_location',
                    condition: 'is_empty',
                },
                description:
                    'OAuth client secret. Used only when there is no readable service-account keyfile.',
            },
            {
                key: 'gdrive_sa_location',
                label: 'Service Account Location',
                type: 'text',
                section: 'Authentication',
                required: false,
                description:
                    'Path to a Google Drive service-account JSON keyfile. Used in preference to the OAuth Client ID / Secret when the file exists; if the path is missing, CHUB falls back to them.',
            },
            {
                key: 'token',
                label: 'Token (JSON)',
                type: 'json',
                section: 'Authentication',
                required: false,
                placeholder:
                    '{\n  "access_token": "ya29.a0AfH6SMBEXAMPLEEXAMPLETOKEN",\n  "refresh_token": "1",\n  "scope": "https://www.googleapis.com/auth/drive",\n  "token_type": "Bearer",\n  "expiry_date": 1712345678901\n}',
                // Intentionally NOT hidden when a service account is set: you can
                // sync via the SA (reads need no quota) yet still upload via OAuth
                // (as you), since an SA can't own files in a personal Drive.
                description:
                    'OAuth2 token JSON — authenticates as YOU, so uploaded posters are owned by ' +
                    'you and can be shared (unlike a service account, which has no storage quota ' +
                    'and cannot own files in a personal Drive). Used when no service-account file ' +
                    'is set. To get it: install rclone (rclone.org/install), run ' +
                    'rclone authorize "drive" (or rclone authorize "drive" "CLIENT_ID" ' +
                    '"CLIENT_SECRET" with your own OAuth app), sign in + authorize in the browser, ' +
                    'then paste the entire token JSON (from { to }) here.',
            },
            {
                key: 'gdrive_list',
                label: 'Google Drive List',
                type: 'object_array',
                displayType: 'gdrive',
                section: 'Authentication',
                alwaysExpanded: true,
                required: false,
                description: 'Each entry contains id, location, and name.',
                bulkPreset: {
                    presetUrl: '/api/gdrive-presets',
                    locationTemplate: '{base}/{style}/{name}',
                },

                fields: [
                    {
                        key: 'preset',
                        label: 'Gdrive Presets',
                        type: 'presets',
                        presetType: 'gdrive',
                        presetUrl: '/api/gdrive-presets',
                        identifierField: 'name',
                        moduleConfigKey: 'gdrive_list',
                        targetFields: ['name', 'id'],
                        required: false,
                        exclude_on_save: true,
                        description: 'Select a preset configuration for Google Drive.',
                        presetHandler: true,
                    },
                    {
                        key: 'name',
                        label: 'Name',
                        type: 'text',
                        required: true,
                        description: 'Friendly name for this Google Drive entry.',
                    },
                    {
                        key: 'id',
                        label: 'GDrive ID',
                        type: 'text',
                        required: true,
                        description: 'Unique ID of the Google Drive folder or file.',
                    },
                    {
                        key: 'location',
                        label: 'Location',
                        type: 'dir',
                        required: true,
                        checkWritable: true,

                        description: 'Local directory to sync with the specified Google Drive ID.',
                    },
                    {
                        key: 'search_only',
                        label: 'Browse only',
                        type: 'check_box',
                        required: false,
                        description:
                            'Off (default) = this drive is used for poster matching automatically — ' +
                            'no need to also add its location to Poster Renamerr source dirs. ' +
                            'On = browse-only: its posters show in Assets Search but are never ' +
                            'matched or applied (for "Extras" drives).',
                    },
                ],
            },
            // ─── Options ───────────────────────────────────────────────
            {
                key: 'verbose',
                label: 'Verbose',
                type: 'check_box',
                section: 'Options',
                description:
                    'Log every file rclone copies, deletes, updates, or renames. Useful for tracing what changed; can be noisy on large syncs.',
            },
            {
                key: 'log_level',
                label: 'Log Level',
                type: 'dropdown',
                section: 'Options',
                options: ['debug', 'info'],
                required: true,
                description: 'Set the logging verbosity for Google Drive sync.',
            },
            {
                key: 'dry_run',
                label: 'Dry Run',
                type: 'check_box',
                description:
                    'Pass --dry-run to rclone — log every file that would be copied or deleted without touching the local filesystem.',
            },
        ],
    },

    {
        key: 'poster_renamerr',
        label: 'Poster Renamerr',
        columns: [
            { id: 'in', label: 'Inputs', icon: 'input' },
            { id: 'out', label: 'Output & pipeline', icon: 'upload' },
        ],
        sections: [
            { id: 'sources', title: 'Source directories', column: 'in', kind: 'form' },
            { id: 'targets', title: 'Instances & Plex', column: 'in', kind: 'form' },
            { id: 'music', title: 'Music art', column: 'in', kind: 'form' },
            {
                id: 'output',
                title: 'Output',
                column: 'out',
                kind: 'pass',
                modeField: 'apply_method',
                actionLabel: 'Apply method',
                subtitle: 'How matched posters are applied.',
            },
            {
                id: 'chain',
                title: 'Chained actions',
                column: 'out',
                kind: 'form',
                subtitle: 'Extra steps to run in the same pass.',
            },
            { id: 'logging', title: 'Logging', column: 'out', kind: 'form' },
        ],
        fields: [
            // ─── Output (Apply) ────────────────────────────────────────
            {
                key: 'apply_method',
                label: 'Apply Method',
                type: 'segmented',
                section: 'output',
                options: [
                    { value: 'plex', label: 'Plex' },
                    { value: 'kometa', label: 'Kometa' },
                ],
                required: true,
                description: 'Plex uploads straight to Plex · Kometa writes to the destination.',
                helpText:
                    'Where matched posters go (either/or). "Plex" uploads posters straight to Plex for the instances whose "Upload to this Plex instance" box is ticked below — nothing is written to disk. "Kometa" renames/copies posters into the Destination Directory for Kometa to apply and uploads none of them to Plex. Online artist and album pictures go to Plex with either one. The Destination Directory / File Action / Asset folders settings apply to the "Kometa" method.',
            },
            {
                key: 'action_type',
                label: 'File Action',
                type: 'dropdown',
                section: 'output',
                conditional: KOMETA_ONLY,
                options: ['copy', 'move', 'hardlink', 'symlink'],
                required: true,
                description: 'How Kometa places files at the destination.',
                helpText:
                    'Kometa method: how matched posters reach the destination. "hardlink" is fastest and saves disk space, but only works when source and destination are inside the same container volume (e.g. one /data mount): separate /posters and /kometa volumes cannot hardlink, even on one disk. "move" deletes each source poster once it is placed (not while Border Replacerr runs after rename); a poster CHUB cannot delete from the Source Directories or Music Art Source Directories is still placed, stays in its source folder, and is logged as a warning. "copy" is safest if you are unsure.',
            },
            {
                key: 'destination_dir',
                label: 'Destination Directory',
                type: 'dir',
                checkWritable: true,
                section: 'output',
                conditional: KOMETA_ONLY,
                required: true,
                description: 'Where Kometa writes renamed posters.',
                helpText:
                    'Kometa method: where renamed posters are written. Plex/Kometa-compatible asset folder structure when "Asset folders" is enabled below.',
            },
            {
                key: 'asset_folders',
                label: 'Asset folders (per-show)',
                type: 'check_box',
                section: 'output',
                conditional: KOMETA_ONLY,
                description: 'Plex-style per-show folders instead of flat filenames.',
                helpText:
                    'Kometa method: enable Plex-style folder layout: destination/<Show Name>/poster.jpg + Season01.jpg. When off, files are flat: destination/<Show Name>_Season01.jpg.',
            },
            // ─── Source directories ────────────────────────────────────
            {
                key: 'source_dirs',
                label: 'Source Directories',
                type: 'dirlist_dragdrop',
                checkWritable: [KOMETA_ONLY, MOVE_ONLY, NO_BORDER_PASS],
                section: 'sources',
                required: true,
                bulkSource: 'gdrive',
                priorityOrder: true,
                description: 'Folders scanned for posters — bottom of the list wins on conflicts.',
                helpText:
                    'Folders scanned for poster assets. Bulk-add the Google Drives you configured in Sync GDrive, or add directories individually. Drag to set priority — later directories win when multiple sources have a poster for the same item (bottom of the list takes precedence). With File Action "move" (and Border Replacerr not run after rename), CHUB deletes each poster from here once it is placed; one it cannot delete is still placed, stays here, and is logged as a warning.',
            },
            {
                key: 'sync_posters',
                label: 'Sync from Google Drive first',
                type: 'check_box',
                section: 'sources',
                description: 'Run Sync GDrive before each run so sources are current.',
                helpText:
                    'Run Sync Gdrive before each Poster Renamerr run so the source directories are up to date. Requires Sync Gdrive to be configured.',
            },
            // ─── Instances & Plex scope (Targets) ──────────────────────
            {
                key: 'instances',
                label: 'Instances',
                type: 'instances',
                section: 'targets',
                required: true,
                instance_types: ['radarr', 'sonarr', 'lidarr'],
                valueFormat: 'string',
                description:
                    'Radarr/Sonarr/Lidarr instances supply the media list to match posters against.',
            },
            {
                key: 'plex_scope',
                label: 'Plex Libraries',
                type: 'plex_scope',
                section: 'targets',
                add_posters_option: true,
                add_posters_hint:
                    'Used when Apply Method is set to Plex. Online artist and album pictures need it whatever the Apply Method.',
                match_collections_option: true,
                description:
                    'Plex servers to upload to, and the libraries to match collections from. Uploads go to every enabled library.',
                helpText:
                    'Plex instances to upload posters to and/or match collections from. ' +
                    'Pick libraries to scope collection matching (empty = all enabled libraries). ' +
                    'Enable "Upload posters" per instance for the Plex apply method and for online artist and album pictures.',
            },
            // ─── Chained actions (Pipeline) ────────────────────────────
            {
                key: 'run_border_replacerr',
                label: 'Run Border Replacerr after rename',
                type: 'check_box',
                section: 'chain',
                description: 'Hand renamed posters to Border Replacerr afterward.',
                helpText:
                    'After files are renamed, hand the manifest to Border Replacerr so it can recolor or strip the white TPDB border on just those posters. Configure colors in the Border Replacerr module.',
            },
            {
                key: 'run_asset_renamerr',
                label: 'Run Asset Renamerr after rename',
                type: 'check_box',
                section: 'chain',
                description: 'Also run Asset Renamerr in the same pass (logos, art, backgrounds).',
                helpText:
                    "After posters are processed, run Asset Renamerr in the same pass to apply logos, square art, backgrounds, and banners — reusing this run's Google Drive sync, source scan, and media/Plex data so nothing is fetched twice. Configure the asset types, sources, and apply method in the Asset Renamerr module.",
            },
            {
                key: 'episode_cards',
                label: 'Place episode cards',
                type: 'check_box',
                section: 'chain',
                description: 'Use the episode title cards in your source folders.',
                helpText:
                    "Puts a card on each episode you have, where the posters go. Kometa: beside the show posters; a file of your own that is there already stays. Plex: uploaded to each episode, over the picture it has. Turning this off takes CHUB's cards out again. Kometa: only the files, Plex keeps a card it already shows, unless Kometa puts an overlay on that episode. Plex: an episode that shows another uploaded picture, such as a card with a Kometa overlay, keeps it. File names and details: Modules page of the CHUB wiki.",
            },
            {
                key: 'clean_orphan_assets',
                label: 'Clean orphan assets after rename',
                type: 'check_box',
                section: 'chain',
                conditional: KOMETA_ONLY,
                description: 'Clean orphaned posters at the destination after renaming.',
                helpText:
                    "After renaming, scans the destination for orphan posters — files whose media no longer exists in your instances — and acts on them. A poster is kept if its {tmdb-N}/{tvdb-N}/{mbid-…} tag or its title still matches the library; it's flagged only when both miss. Source dirs are excluded (gdrive sources re-download on next sync; personal dirs aren't CHUB's to touch). The action (report / move / remove) follows Orphan Assets Mode in Poster Cleanarr.",
            },
            {
                key: 'report_unmatched_assets',
                label: 'Report unmatched assets',
                type: 'check_box',
                section: 'chain',
                description: 'Log source posters that matched no media.',
                helpText:
                    'Log a summary of source posters that could not be matched to any media. Useful for spotting filename typos or missing IDs on the asset side.',
            },
            {
                key: 'upload_delay_ms',
                label: 'Upload delay (ms)',
                type: 'number',
                section: 'chain',
                conditional: PLEX_ONLY,
                description: 'Pause after each Plex upload (ms). 0 = none.',
                helpText:
                    'Optional pause after each poster uploaded to Plex, to be gentle on the server during large runs. 0 = no delay (default). Only applied after an actual upload, never after a skip. Try 50 if your Plex struggles under bursts.',
            },
            {
                key: 'skip_unchanged_uploads',
                label: 'Skip unchanged posters',
                type: 'check_box',
                section: 'chain',
                conditional: PLEX_ONLY,
                description: 'Plex only — skip re-processing posters whose source is unchanged.',
                helpText:
                    'Plex apply only. Skip re-staging (copy → border → upload) a poster whose source is unchanged since it was last applied, instead of reprocessing every poster each run. Makes a scheduled run a near no-op for a stable library. Note: because it keys on the source file, adding a Plex library or changing border settings won’t re-apply to unchanged posters until their source changes — turn this off (or force a run) once to backfill in that case.',
            },
            // ─── Logging ───────────────────────────────────────────────
            {
                key: 'log_level',
                label: 'Log Level',
                type: 'dropdown',
                section: 'logging',
                options: ['debug', 'info'],
                required: true,
                description: 'debug = per-file decisions · info = normal.',
                helpText:
                    '"debug" prints per-file decisions and is useful when investigating a missing match; "info" is the normal cron-friendly level.',
            },
            {
                key: 'print_only_renames',
                label: 'Log only renamed files',
                type: 'check_box',
                section: 'logging',
                description: 'Only log newly renamed or copied files.',
                helpText:
                    'Quiet the log by suppressing entries for files that are already up to date. Only newly renamed/copied files are logged.',
            },
            {
                key: 'dry_run',
                label: 'Dry Run',
                type: 'check_box',
                description: 'Log every action without writing to disk or uploading.',
                helpText:
                    'Walk the full pipeline and log every action that would be taken — but write nothing to disk and upload nothing to Plex.',
            },
            // ─── Music (shown when a Lidarr is selected under Instances, or a value is set) ──
            {
                key: 'music_source_dirs',
                label: 'Music Art Source Directories',
                type: 'dirlist_dragdrop',
                checkWritable: [KOMETA_ONLY, MOVE_ONLY, NO_BORDER_PASS],
                section: 'music',
                conditional: {
                    field: 'instances',
                    condition: 'instance_type_selected',
                    value: 'lidarr',
                    api_lookup: 'instances',
                    show_when_set: true,
                },
                description: 'Folders holding your custom artist / album art.',
                helpText:
                    'Folders holding your custom ARTIST/ALBUM art. Files here are recognized as music by folder layout (<Artist>/artist.jpg or poster.jpg, <Artist>/<Album>/cover.jpg) or a flat "Artist.jpg" / "Artist - Album.jpg" name; an {mbid-<id>} tag overrides identity (and works in the regular Source Directories too). Kept separate so a flat "Title.jpg" is never mistaken for a movie poster. With File Action "move" (and Border Replacerr not run after rename), CHUB deletes each file from here once it is placed; one it cannot delete is still placed, stays here, and is logged as a warning.',
            },
            {
                key: 'artist_sources',
                label: 'Artist Pictures From (priority order)',
                type: 'multiselect',
                section: 'music',
                conditional: {
                    field: 'instances',
                    condition: 'instance_type_selected',
                    value: 'lidarr',
                    api_lookup: 'instances',
                },
                placeholder: 'Add source…',
                options: [
                    { value: 'local', label: 'My own files' },
                    { value: 'fanart', label: 'fanart.tv' },
                    { value: 'audiodb', label: 'TheAudioDB' },
                ],
                description: 'Where artist pictures come from; the first that has one is used.',
                helpText:
                    'fanart.tv and TheAudioDB are looked up by MusicBrainz ID and need their key under Settings → General. Their pictures go straight to Plex, whatever the Apply Method, so a Plex server needs "Upload posters" on under Plex Libraries. A source ahead of "My own files" goes before a file you have, unless you picked that file by hand; leave "My own files" out to use online pictures only. A run stops its lookups after 30 minutes and goes on the next time. With Kometa as Apply Method, a file of yours that CHUB placed and no longer uses leaves the asset folder. One you put there yourself stays, and Kometa can use it.',
            },
            {
                key: 'album_sources',
                label: 'Album Covers From (priority order)',
                type: 'multiselect',
                section: 'music',
                conditional: {
                    field: 'instances',
                    condition: 'instance_type_selected',
                    value: 'lidarr',
                    api_lookup: 'instances',
                },
                placeholder: 'Add source…',
                options: [
                    { value: 'local', label: 'My own files' },
                    { value: 'fanart', label: 'fanart.tv' },
                    { value: 'coverart', label: 'Cover Art Archive' },
                    { value: 'audiodb', label: 'TheAudioDB' },
                ],
                description: 'Where album covers come from; the first that has one is used.',
                helpText:
                    'Works as Artist Pictures From. The Cover Art Archive needs no key. An album that shares its artist, name and year with another in Lidarr is left alone, because Plex does not say which of the two it is.',
            },
            {
                key: 'music_online_replaces',
                label: 'Online Pictures Replace',
                type: 'dropdown',
                section: 'music',
                conditional: {
                    field: 'instances',
                    condition: 'instance_type_selected',
                    value: 'lidarr',
                    api_lookup: 'instances',
                },
                options: [
                    {
                        value: 'missing',
                        label: 'Only a missing picture, or an artist picture from Last.fm',
                    },
                    { value: 'all', label: 'Every picture, once' },
                ],
                description: 'Which pictures in Plex an online one may replace.',
                helpText:
                    'With "Every picture, once", each artist and album gets an online picture where a source has one, also over a picture you picked in Plex before. A picture you pick in Plex after that stays. Items with a file of your own follow the order of the sources above instead.',
            },
            {
                key: 'music_lock_artist_art',
                label: 'Lock artist art in Plex',
                type: 'check_box',
                section: 'music',
                conditional: {
                    field: 'instances',
                    condition: 'instance_type_selected',
                    value: 'lidarr',
                    api_lookup: 'instances',
                    show_when_set: true,
                },
                description: "Lock artist art in Plex so the music agent can't override it.",
                helpText:
                    "After uploading an artist poster, lock the artist's thumb/art in Plex so the music agent can't re-derive it from album art on the next refresh. Artist-only — album covers are sticky and never need this. Enable only if you see artist posters revert.",
            },
            {
                key: 'music_lma_sidecars',
                label: 'Write music art sidecars',
                type: 'check_box',
                section: 'music',
                conditional: {
                    field: 'instances',
                    condition: 'instance_type_selected',
                    value: 'lidarr',
                    api_lookup: 'instances',
                    show_when_set: true,
                },
                description: 'Write image-only art sidecars into Plex music folders.',
                helpText:
                    'Also write image-only sidecar files (cover.jpg for albums, artist-poster.jpg / background.jpg for artists) into your Plex music library folders for refresh-proof art. Writes image files only — never touches audio, so seeded music torrents are unaffected. Requires the Local Media Assets agent prioritized in Plex.',
            },
        ],
    },

    {
        key: 'asset_renamerr',
        label: 'Asset Renamerr',
        columns: [
            { id: 'in', label: 'Inputs', icon: 'input' },
            { id: 'out', label: 'Output & pipeline', icon: 'upload' },
        ],
        sections: [
            { id: 'assets', title: 'Asset types', column: 'in', kind: 'form' },
            { id: 'source', title: 'Source', column: 'in', kind: 'form' },
            {
                id: 'apply',
                title: 'Apply',
                column: 'out',
                kind: 'pass',
                modeField: 'apply_method',
                actionLabel: 'Apply method',
                subtitle: 'How matched assets are applied.',
            },
            { id: 'targets', title: 'Instances & Plex', column: 'out', kind: 'form' },
            { id: 'logging', title: 'Logging', column: 'out', kind: 'form' },
        ],
        fields: [
            {
                key: 'log_level',
                label: 'Log Level',
                type: 'dropdown',
                section: 'logging',
                options: ['debug', 'info'],
                required: true,
                description: 'debug = per-item source & apply decisions · info = normal.',
                helpText:
                    'Set the logging verbosity. "debug" prints per-item source resolution and apply decisions.',
            },
            {
                key: 'dry_run',
                label: 'Dry Run',
                type: 'check_box',
                description: 'Log every action without writing to disk or uploading.',
                helpText:
                    'Walk the full pipeline and log every action that would be taken — but write nothing to disk and upload nothing to Plex.',
            },
            {
                key: 'print_only_renames',
                label: 'Log only applied assets',
                type: 'check_box',
                section: 'logging',
                description: 'Only log newly applied assets.',
                helpText:
                    'Quiet the log by suppressing entries for assets that were already up to date.',
            },
            // ─── Asset types ───────────────────────────────────────────
            {
                key: 'asset_types',
                label: 'Asset Types',
                type: 'array',
                section: 'assets',
                suggestions: ['logo', 'background', 'squareart'],
                allowCustom: false,
                placeholder: 'Add asset type…',
                description: 'Which asset types to manage (logo, background, squareart).',
                helpText:
                    'Which additional asset types to manage. Logo, background and square art all work on BOTH apply methods — square art needs Kometa 2.4.5 or newer on the "kometa" path (older versions ignore the file). Seasons are narrower: Kometa reads only season backgrounds, never season logos or square art.',
            },
            // ─── Source ────────────────────────────────────────────────
            {
                key: 'sources',
                label: 'Primary Source',
                type: 'primary_source',
                section: 'source',
                options: [
                    { value: 'local', label: 'Prefer local files (fanart.tv fallback)' },
                    { value: 'fanart', label: 'Prefer fanart.tv (local fallback)' },
                ],
                required: true,
                description: 'Prefer local files or fanart.tv — the other is the fallback.',
                helpText:
                    'Which image source to prefer; the other is automatically used as a fallback when the preferred source has no image for an item. "local" = files scanned from Source Directories (g-drive synced). "fanart" = logos + backgrounds from fanart.tv, ranked by community likes (requires your fanart.tv personal API key below; supplies logo + background only — square art always comes from local files). With a Lidarr and the background type selected, an artist that shows no background in Plex gets one from fanart.tv or TheAudioDB, if they have one and their key is set; a file of yours in the folders the run reads goes first. Online images need Apply Method Plex.',
            },
            {
                key: 'source_dirs',
                label: 'Source Directories',
                type: 'dirlist_dragdrop',
                checkWritable: [KOMETA_ONLY, MOVE_ONLY],
                section: 'source',
                description: 'Folders scanned for local asset files. Bottom of the list wins.',
                helpText:
                    'Folders scanned for asset files named like "Title (Year) {tmdb-123} - Logo.png". Drag to set priority — later directories win when multiple sources have the same asset (bottom takes precedence). Used by the "local" source. With File Action "move" on the Kometa path, CHUB deletes each asset from here once it is placed; one it cannot delete is still placed, stays here, and is logged as a warning.',
            },
            {
                key: 'music_source_dirs',
                label: 'Music Art Source Directories',
                type: 'dirlist_dragdrop',
                checkWritable: [KOMETA_ONLY, MOVE_ONLY],
                section: 'source',
                conditional: {
                    field: 'instances',
                    condition: 'instance_type_selected',
                    value: 'lidarr',
                    api_lookup: 'instances',
                    show_when_set: true,
                },
                description: 'Folders holding your own backgrounds for artists.',
                helpText:
                    'Folders holding your own backgrounds for Lidarr\'s artists, named <Artist>/background.jpg or "Artist - Background.jpg". A run started by Poster Renamerr reads Poster Renamerr\'s folders instead of these; its own field for them shows once a Lidarr is selected there. With File Action "move" on the Kometa path, CHUB deletes each file from here once it is placed; one it cannot delete is still placed, stays here, and is logged as a warning. File names and albums: Modules page of the CHUB wiki.',
            },
            {
                key: 'sync_assets',
                label: 'Sync from Google Drive first',
                type: 'check_box',
                section: 'source',
                description: 'Run Sync GDrive before a standalone run.',
                helpText:
                    'Run Sync Gdrive before each standalone Asset Renamerr run so the source directories are up to date. Not needed when running via Poster Renamerr\'s "Run Asset Renamerr after rename" (that pass reuses the poster sync).',
            },
            {
                key: 'tmdb_language',
                label: 'Image Languages (priority order)',
                type: 'multiselect',
                section: 'source',
                placeholder: 'Add language…',
                options: [
                    { value: 'en', label: 'English (en)' },
                    { value: 'es', label: 'Spanish (es)' },
                    { value: 'fr', label: 'French (fr)' },
                    { value: 'de', label: 'German (de)' },
                    { value: 'it', label: 'Italian (it)' },
                    { value: 'pt', label: 'Portuguese (pt)' },
                    { value: 'nl', label: 'Dutch (nl)' },
                    { value: 'ja', label: 'Japanese (ja)' },
                    { value: 'ko', label: 'Korean (ko)' },
                    { value: 'zh', label: 'Chinese (zh)' },
                    { value: 'ru', label: 'Russian (ru)' },
                    { value: 'hi', label: 'Hindi (hi)' },
                    { value: 'ar', label: 'Arabic (ar)' },
                    { value: 'tr', label: 'Turkish (tr)' },
                    { value: 'pl', label: 'Polish (pl)' },
                    { value: 'sv', label: 'Swedish (sv)' },
                    { value: 'da', label: 'Danish (da)' },
                    { value: 'no', label: 'Norwegian (no)' },
                    { value: 'fi', label: 'Finnish (fi)' },
                    { value: 'cs', label: 'Czech (cs)' },
                    { value: 'el', label: 'Greek (el)' },
                    { value: 'he', label: 'Hebrew (he)' },
                    { value: 'th', label: 'Thai (th)' },
                    { value: 'id', label: 'Indonesian (id)' },
                    { value: 'uk', label: 'Ukrainian (uk)' },
                ],
                description: 'Preferred languages for fanart.tv art, in priority order.',
                helpText:
                    'Preferred languages for fanart.tv image selection, in priority order (the order you add them) — the first available language wins, with language-neutral / textless art always allowed as a fallback. Logos prefer your languages then textless; backgrounds prefer textless then your languages. Within a tier, the most-liked image on fanart.tv wins.',
            },
            // ─── Apply ─────────────────────────────────────────────────
            {
                key: 'apply_method',
                label: 'Apply Method',
                type: 'segmented',
                section: 'apply',
                options: [
                    { value: 'plex', label: 'Plex' },
                    { value: 'kometa', label: 'Kometa' },
                ],
                required: true,
                description: 'Plex uploads straight to Plex · Kometa writes to the destination.',
                helpText:
                    '"Plex" uploads images straight to Plex via plexapi — logo, background, and squareart — for the instances whose "Upload to this Plex instance" box is ticked below. "Kometa" renames/copies files into the Destination Directory using Kometa asset names (logo.ext, background.ext, square.ext, and Season##_background.ext for seasons) for Kometa to apply. Square art needs Kometa 2.4.5+. Keep this module\'s Asset Folders setting identical to Poster Renamerr\'s — Kometa has a single asset_folders toggle, so a mismatch leaves half the tree unread. On the Kometa path, keep dimensional_asset_rename turned OFF in your Kometa config: it classifies unrecognised asset-folder images by aspect ratio, so a wide logo.png gets renamed to background.png and a square one to poster.png.',
            },
            {
                key: 'destination_dir',
                label: 'Destination Directory',
                type: 'dir',
                checkWritable: true,
                section: 'apply',
                conditional: KOMETA_ONLY,
                description: 'Kometa assets directory for renamed assets.',
                helpText:
                    'Kometa assets directory where renamed assets are written. Required when Apply Method is "kometa".',
            },
            {
                key: 'action_type',
                label: 'File Action',
                type: 'dropdown',
                section: 'apply',
                conditional: KOMETA_ONLY,
                options: ['copy', 'move', 'hardlink', 'symlink'],
                required: true,
                description: 'How Kometa places files at the destination.',
                helpText:
                    'How matched assets reach the destination on the "kometa" path. "hardlink" is fastest and saves disk, but only works when source and destination are inside the same container volume (e.g. one /data mount): separate /posters and /kometa volumes cannot hardlink, even on one disk. "move" deletes each source file once it is placed; one CHUB cannot delete is still placed, stays in its Source Directory, and is logged as a warning. "copy" is safest.',
            },
            {
                key: 'asset_folders',
                label: 'Asset folders (per-title)',
                type: 'check_box',
                section: 'apply',
                conditional: KOMETA_ONLY,
                description: 'Kometa-style per-title folders instead of flat filenames.',
                helpText:
                    'Kometa-style folder layout: destination/<Title (Year)>/logo.png. When off, files are flat: destination/<Title (Year)>_logo.png. Match this to your Kometa configuration.',
            },
            // ─── Targets ───────────────────────────────────────────────
            {
                key: 'instances',
                label: 'Instances',
                type: 'instances',
                section: 'targets',
                required: true,
                instance_types: ['radarr', 'sonarr', 'lidarr'],
                valueFormat: 'string',
                description:
                    'Radarr, Sonarr and Lidarr instances supply the media list to match assets against. Lidarr: artists get backgrounds.',
            },
            {
                key: 'plex_scope',
                label: 'Plex Libraries',
                type: 'plex_scope',
                section: 'targets',
                add_posters_option: true,
                match_collections_option: true,
                description:
                    'Plex servers and libraries to upload assets to and match collections from. None picked = every enabled library. For artists and albums, pick your music library too.',
                helpText:
                    'Plex instances to upload assets (logo/background/squareart) to and/or match collections from. ' +
                    'Assets go only to the libraries you pick (empty = all enabled libraries). ' +
                    'Enable "Upload posters" per instance for the Plex apply method.',
            },
        ],
    },

    {
        key: 'border_replacerr',
        label: 'Border Replacerr',
        fields: [
            {
                key: 'log_level',
                label: 'Log Level',
                type: 'dropdown',
                options: ['debug', 'info'],
                required: true,
                description:
                    '"debug" prints per-poster crop/replace decisions; "info" is the normal cron-friendly level.',
            },
            {
                key: 'dry_run',
                label: 'Dry Run',
                type: 'check_box',
                description:
                    'Walk the full pipeline and log every poster that would be re-bordered — but write nothing to disk.',
            },
            // ─── Paths ─────────────────────────────────────────────────
            {
                key: 'source_dirs',
                label: 'Source Directories',
                type: 'dirlist_dragdrop',
                section: 'Paths',
                description:
                    'Folders scanned for poster assets when Border Replacerr is run on its own (not via Poster Renamerr). Drag to set priority — later directories win when multiple sources have a poster for the same item (bottom of the list takes precedence).',
            },
            {
                key: 'destination_dir',
                label: 'Destination Directory',
                type: 'dir',
                checkWritable: true,
                section: 'Paths',
                description:
                    'Where re-bordered posters are written when Border Replacerr is run on its own. When triggered via Poster Renamerr, the manifest path is used instead and this field is ignored.',
            },
            // ─── Border ────────────────────────────────────────────────
            {
                key: 'border_width',
                label: 'Border Width (px)',
                type: 'number',
                section: 'Border',
                required: true,
                placeholder: '26',
                description:
                    'Width of the new border in pixels. Each edge is first cropped by 26px, the white border TPDB-standard posters ship with, or by this width if wider; 0 crops nothing and adds no border. Posters without that white border lose this much real artwork, and a border under 26px trims a little more from two edges to keep the art in proportion. Themed border art ignores this setting: it is laid over the whole poster, uncropped.',
            },
            {
                key: 'border_colors',
                label: 'Border Colors',
                type: 'color_list',
                section: 'Border',
                description:
                    'Default border colors used when no holiday window is active. With a Solid band, the color of a poster depends only on its source file and this list, so it stays the same from run to run. Pick richer per-holiday palettes and themed border art on the Border Replacerr page.',
            },
            {
                key: 'band_style',
                label: 'Band Style',
                type: 'segmented',
                section: 'Border',
                options: [
                    { value: 'solid', label: 'Solid' },
                    { value: 'gradient', label: 'Gradient' },
                ],
                description:
                    "Solid gives each poster one of the colors. Gradient blends all of them across every poster, in list order: Border Colors, the active holiday's colors, or Season Border Colors. A list of one color stays solid. These band settings apply to every color border, season posters included.",
            },
            {
                key: 'gradient_direction',
                label: 'Gradient Direction',
                type: 'segmented',
                section: 'Border',
                options: [
                    { value: 'vertical', label: 'Top to bottom' },
                    { value: 'horizontal', label: 'Left to right' },
                    { value: 'diagonal', label: 'Diagonal' },
                ],
                conditional: { field: 'band_style', condition: 'equals', value: 'gradient' },
                description:
                    'Where the first color sits: the top edge, the left edge, or the top-left corner.',
            },
            {
                key: 'inner_edge',
                label: 'Inner Edge',
                type: 'segmented',
                section: 'Border',
                options: [
                    { value: 'none', label: 'None' },
                    { value: 'glow', label: 'Glow' },
                    { value: 'fade', label: 'Fade' },
                ],
                description:
                    "Glow shades the artwork just inside the border; Fade blends the border's own colors into it. Color borders only: themed border art and a 0px border are left as they are.",
            },
            {
                key: 'inner_edge_width',
                label: 'Inner Edge Width (px)',
                type: 'number',
                section: 'Border',
                required: true,
                min: 1,
                max: 200,
                placeholder: '8',
                conditional: { field: 'inner_edge', condition: 'not_equals', value: 'none' },
                description: 'How far the glow or fade reaches into the artwork.',
            },
            {
                key: 'glow_color',
                label: 'Glow Color',
                type: 'color',
                section: 'Border',
                required: true,
                conditional: { field: 'inner_edge', condition: 'equals', value: 'glow' },
                description: 'The color of the glow; black darkens the artwork.',
            },
            {
                key: 'glow_opacity',
                label: 'Glow Opacity (%)',
                type: 'number',
                section: 'Border',
                required: true,
                min: 0,
                max: 100,
                placeholder: '70',
                conditional: { field: 'inner_edge', condition: 'equals', value: 'glow' },
                description:
                    'How strong the glow is beside the border; it fades to nothing across the Inner Edge Width.',
            },
            {
                key: 'corner_radius',
                label: 'Corner Radius (px)',
                type: 'number',
                section: 'Border',
                required: true,
                min: 0,
                max: 500,
                placeholder: '0',
                description:
                    "For apps that round poster corners: enter how far they round them, and the border's inside corners follow the curve so it keeps one width all round. 0, or a radius no wider than the border, keeps square corners. Color borders only.",
            },
            {
                key: 'season_border_mode',
                label: 'Season Posters',
                type: 'segmented',
                section: 'Border',
                options: [
                    { value: 'inherit', label: 'Same as posters' },
                    { value: 'remove', label: 'No border' },
                    { value: 'colors', label: 'Own colors' },
                ],
                description:
                    'Season posters, Specials included, get the same border as other posters, no border, or colors of their own. No border and Own colors hold all year: a holiday changes only the other posters.',
            },
            {
                key: 'season_border_colors',
                label: 'Season Border Colors',
                type: 'color_list',
                section: 'Border',
                conditional: { field: 'season_border_mode', condition: 'equals', value: 'colors' },
                description: 'Colors for season posters. Leave empty for no border.',
            },
            {
                key: 'season_border_width',
                label: 'Season Border Width (px)',
                type: 'number',
                section: 'Border',
                min: 0,
                max: 200,
                conditional: {
                    field: 'season_border_mode',
                    condition: 'not_equals',
                    value: 'inherit',
                },
                description:
                    'Border Width for season posters: each edge is cropped by 26px, or by this width if wider (0 crops nothing), and Own colors fill this width. Blank uses Border Width.',
            },
            // ─── Holidays ──────────────────────────────────────────────
            {
                key: 'holidays',
                label: 'Holidays',
                type: 'object_array',
                section: 'Holidays',
                displayType: 'replacerr',
                description:
                    "Add the holidays you want themed borders for and set their date windows here. Pick colors and themed border art on the Border Replacerr page — when today falls inside a holiday's window, that holiday's styling is used instead of the defaults. When windows overlap, the shortest one wins.",
                fields: [
                    {
                        key: 'preset',
                        label: 'Holiday Presets',
                        type: 'presets',
                        presetType: 'holiday',
                        identifierField: 'name',
                        moduleConfigKey: 'holidays',
                        targetFields: ['name', 'schedule', 'colors'],
                        description:
                            'Picking a preset prefills name, date window, and default colors. Customize colors and pick border art on the Border Replacerr page.',
                        presetHandler: true,
                    },
                    {
                        key: 'name',
                        label: 'Holiday Name',
                        type: 'text',
                        required: true,
                        description: 'Name of the holiday for color override.',
                    },
                    {
                        key: 'schedule',
                        label: 'Schedule',
                        type: 'holiday_schedule',
                        required: false,
                        description: 'Schedule for when the holiday override is active.',
                    },
                ],
            },
            {
                key: 'rules',
                label: 'Plex Rules',
                type: 'object_array',
                section: 'Plex Rules',
                displayType: 'border_rules',
                description:
                    "Border films and series by a Plex label, genre or collection; seasons follow their series. A run with films or series to border asks the enabled Plex servers in Settings → Instances, in the film and series libraries CHUB may use there, and the first rule that applies to a poster wins, over a holiday too. Collection posters, album covers and seasons with their own border mode keep their normal border; Skip covers those seasons too. If Plex can't be read, the border pass changes no poster and the run fails, naming the cause. Plex upload method with Skip unchanged posters on: a rule change, or a tag changed in Plex, reaches a poster when its source changes; turn Skip unchanged off for one run to apply it to all.",
                fields: [
                    {
                        key: 'name',
                        label: 'Rule Name',
                        type: 'text',
                        required: true,
                        description: 'Shown in the run log.',
                    },
                    {
                        key: 'match',
                        label: 'Match',
                        type: 'dropdown',
                        options: ['label', 'genre', 'collection'],
                        default: 'label',
                        required: true,
                        description:
                            'What the value is: a Plex label, a genre, or a collection (its films and series).',
                    },
                    {
                        key: 'value',
                        label: 'Value',
                        type: 'plex_rule_value',
                        required: true,
                        description:
                            "The label, genre or collection name as Plex shows it (any letter case). Plex's values for the chosen Match are suggested as you type.",
                    },
                    {
                        key: 'mode',
                        label: 'Mode',
                        type: 'dropdown',
                        options: ['include', 'except', 'skip'],
                        default: 'include',
                        required: true,
                        description:
                            'include: matching posters get these colors. except: posters Plex has in the searched libraries that do not match get them; a poster Plex lacks keeps its normal border. skip: matching posters are left as their source file, like the Exclusion List.',
                    },
                    {
                        key: 'colors',
                        label: 'Colors',
                        type: 'color_list',
                        default: [],
                        description:
                            'The border colors for include and except, using the Band Style above. Empty removes the border. Skip ignores them.',
                    },
                    {
                        key: 'width',
                        label: 'Border Width (px)',
                        type: 'number',
                        min: 0,
                        max: 200,
                        conditional: { field: 'mode', condition: 'not_equals', value: 'skip' },
                        description:
                            "This rule's Border Width: each edge is cropped by 26px, or by this width if wider (0 crops nothing), and its colors fill this width. Blank uses Border Width.",
                    },
                ],
            },
            // ─── Filters ───────────────────────────────────────────────
            {
                key: 'exclusion_list',
                label: 'Exclusion List',
                type: 'textarea',
                section: 'Filters',
                description:
                    "Media titles to skip entirely (one per line). Matched against the poster's associated media title — useful for keeping a few specific shows on their original border.",
            },
            {
                key: 'ignore_folders',
                label: 'Ignore Folders',
                type: 'textarea',
                section: 'Filters',
                description:
                    'Source folder names to skip (one per line). Posters whose source folder matches any entry are left untouched.',
            },
        ],
    },

    {
        key: 'upgradinatorr',
        label: 'Upgradinatorr',
        fields: [
            {
                key: 'dry_run',
                label: 'Dry Run',
                type: 'check_box',
                description: 'Simulate upgrade actions without making changes.',
            },
            {
                key: 'instances_list',
                label: 'Instance profiles',
                type: 'object_array',
                displayType: 'upgradinatorr',
                alwaysExpanded: true,

                description:
                    'Profiles can run with the main Upgradinatorr schedule or on their own schedule.',
                fields: [
                    {
                        key: 'enabled',
                        label: 'Enabled',
                        type: 'check_box',
                        defaultValue: true,
                        description:
                            'Uncheck to temporarily opt this profile out without deleting its settings. Disabled profiles are skipped on both scheduled and manual runs.',
                    },
                    {
                        key: 'label',
                        label: 'Profile Name',
                        type: 'text',
                        required: false,
                        placeholder: 'Movies 4K upgrades',
                        description:
                            'Optional display name used in the profile list and scheduler logs.',
                    },
                    {
                        key: 'instance',
                        label: 'Instance',
                        type: 'dropdown',
                        options_source: 'api_instances',
                        options_filter: ['radarr', 'sonarr', 'lidarr'],
                        required: true,
                        description: 'Select the instance to upgrade (Radarr, Sonarr, or Lidarr).',
                    },
                    {
                        key: 'schedule',
                        label: 'Profile Schedule',
                        type: 'schedule',
                        required: false,
                        description:
                            'Optional schedule for this profile. Leave empty to run only when the main Upgradinatorr schedule or Run button runs.',
                    },
                    {
                        key: 'search_mode',
                        label: 'Search Mode',
                        type: 'dropdown',
                        options: ['upgrade', 'missing', 'cutoff'],
                        defaultValue: 'upgrade',
                        required: false,
                        description:
                            'Upgrade: search all untagged items for better quality. Missing: search only items with no files. Cutoff: search items below quality profile cutoff.',
                    },
                    {
                        key: 'count_mode',
                        label: 'Count Mode',
                        type: 'dropdown',
                        options: [
                            {
                                value: 'series_artist',
                                labelByType: {
                                    sonarr: 'Series',
                                    lidarr: 'Artist',
                                    default: 'Series / Artist',
                                },
                            },
                            {
                                value: 'season_album',
                                labelByType: {
                                    sonarr: 'Season',
                                    lidarr: 'Album',
                                    default: 'Season / Album',
                                },
                            },
                        ],
                        defaultValue: 'series_artist',
                        required: false,
                        conditional: {
                            field: 'instance',
                            condition: 'instance_type_in',
                            value: ['sonarr', 'lidarr'],
                            api_lookup: 'instances',
                        },
                        descriptionByType: {
                            sonarr: 'Series: Count caps how many series are processed per run (every monitored season of each gets searched). Season: Count caps the number of season searches — safer for trackers; partially-processed series resume next run.',
                            lidarr: 'Artist: Count caps how many artists are processed per run (every monitored album of each gets searched). Album: Count caps the number of album searches — safer for trackers; partially-processed artists resume next run.',
                        },
                    },
                    {
                        key: 'count',
                        label: 'Count',
                        type: 'number',
                        required: true,
                        descriptionByType: {
                            sonarr: 'Items per run. Per Count Mode: whole series (Series mode) or individual season searches (Season mode).',
                            lidarr: 'Items per run. Per Count Mode: whole artists (Artist mode) or individual album searches (Album mode).',
                            default: 'Items per run.',
                        },
                    },
                    {
                        key: 'queue_block_hours',
                        label: 'Skip Items Awaiting Import (hours)',
                        type: 'number',
                        required: false,
                        defaultValue: 72,
                        min: 0,
                        description:
                            'Do not search an item that already has a download sitting in the queue waiting to import, until that download is older than this many hours. Prevents grabbing a second copy of something already on disk. Set to 0 to always search.',
                    },
                    {
                        key: 'max_grabs',
                        label: 'Max Items Grabbed Per Run',
                        type: 'number',
                        required: false,
                        defaultValue: 0,
                        min: 0,
                        description:
                            'Stop the run once this many movies, series or artists have grabbed something. A series or artist counts once, however many seasons or albums it grabs. The rest of the batch stays untagged and is searched next run. Set to 0 for no limit.',
                    },
                    {
                        key: 'min_age_days',
                        label: 'Minimum Release Age (days)',
                        type: 'number',
                        required: false,
                        defaultValue: 0,
                        min: 0,
                        descriptionByType: {
                            radarr: 'Skip movies released within this many days (the earliest of in cinemas, digital and physical; 1 January of the year when none is set). Movies with no date or year are skipped too. Set to 0 to turn off.',
                            sonarr: 'Skip series whose first episode aired within this many days (1 January of the year when no air date is set). Series with no air date or year are skipped too. Set to 0 to turn off.',
                            lidarr: 'Skip albums released within this many days, or with no release date. Set to 0 to turn off.',
                            default:
                                'Skip items released within this many days, or with no release date. Set to 0 to turn off.',
                        },
                    },
                    {
                        key: 'tag_name',
                        label: 'Tag Name',
                        type: 'text',
                        required: false,
                        defaultValue: 'checked',
                        placeholder: 'checked',
                        description:
                            'Marker tag Upgradinatorr adds after searching an item. Leave blank to use "checked".',
                    },
                    {
                        key: 'ignore_tag',
                        label: 'Ignore Tag',
                        type: 'text',
                        placeholder: 'ignore',
                        description:
                            'ARR tag used to exclude media from this profile. Leave blank to use "ignore".',
                    },
                    {
                        key: 'unattended',
                        label: 'Auto reset processed tag',
                        type: 'check_box',
                        description:
                            'When every eligible item has the marker tag, remove that marker tag and start the rotation again.',
                    },
                    {
                        key: 'season_monitored_threshold',
                        label: 'Season Monitored Threshold',
                        type: 'float',
                        min: 0,
                        max: 100,
                        required: true,
                        conditional: {
                            field: 'instance',
                            condition: 'instance_type_equals',
                            value: 'sonarr',
                            api_lookup: 'instances',
                        },
                        description:
                            'Sonarr only: a season is searched only when at least this percentage (0–100) of its episodes are monitored.',
                    },
                ],
            },
            // ─── Logging ───────────────────────────────────────────────
            {
                key: 'log_level',
                label: 'Log Level',
                type: 'dropdown',
                section: 'Logging',
                options: ['debug', 'info'],
                required: true,
                description: 'Set the logging verbosity for upgradinatorr.',
            },
        ],
    },

    {
        key: 'renameinatorr',
        label: 'Renameinatorr',
        fields: [
            // ─── Scope ─────────────────────────────────────────────────
            {
                key: 'instances',
                label: 'Instances',
                type: 'instances',
                section: 'Scope',
                required: true,
                instance_types: ['radarr', 'sonarr', 'lidarr'],
                // Backend: RenameinatorrConfig.instances is List[str].
                valueFormat: 'string',
                description: 'List of Radarr, Sonarr and Lidarr instances to rename.',
            },
            {
                key: 'dry_run',
                label: 'Dry Run',
                type: 'check_box',
                description: 'Simulate renaming without making changes.',
            },
            // ─── Rename behaviour ──────────────────────────────────────
            {
                key: 'rename_folders',
                label: 'Rename Folders',
                type: 'check_box',
                section: 'Rename behaviour',
                description: 'Enable to rename folders as well as files.',
            },
            {
                key: 'refresh_before_rename',
                label: 'Refresh Before Rename',
                type: 'check_box',
                section: 'Rename behaviour',
                description:
                    'Refresh metadata before checking what needs renaming, so renames pick up the latest titles (e.g. Sonarr TBA episodes). Slower; waits for each refresh to finish.',
            },
            {
                key: 'hold_changed_files',
                label: 'Hold Changed Files',
                type: 'check_box',
                section: 'Rename behaviour',
                description:
                    "Ask the arr's parser to read each file's old and new name, and hold back renames that change more than the title (quality, release group, language, episode or edition). Radarr and Sonarr only. After a change to your naming format it can hold renames that are fine: turn it off, and Renameinatorr renames them when it next reaches them. Slower: two parser reads for each file that is renamed.",
            },
            {
                key: 'enable_batching',
                label: 'Enable Batching',
                type: 'check_box',
                section: 'Rename behaviour',
                description: 'Enable batch processing for renaming.',
            },
            {
                key: 'count',
                label: 'Count',
                type: 'number',
                section: 'Rename behaviour',
                description: 'Number of items to rename per operation.',
            },
            {
                key: 'radarr_count',
                label: 'Radarr Count',
                type: 'number',
                section: 'Rename behaviour',
                description: 'Number of Radarr items to process per run.',
            },
            {
                key: 'sonarr_count',
                label: 'Sonarr Count',
                type: 'number',
                section: 'Rename behaviour',
                description: 'Number of Sonarr items to process per run.',
            },
            {
                key: 'lidarr_count',
                label: 'Lidarr Count',
                type: 'number',
                section: 'Rename behaviour',
                description: 'Number of Lidarr artists to process per run.',
            },
            {
                key: 'tag_name',
                label: 'Tag Name',
                type: 'text',
                section: 'Rename behaviour',
                description: 'Tag name to filter items for renaming.',
            },
            // ─── Ignore filters ────────────────────────────────────────
            {
                key: 'ignore_tags',
                label: 'Ignore Tag',
                type: 'text',
                section: 'Ignore filters',
                description:
                    'Skip any item carrying this tag. Items with this tag are excluded from renaming.',
            },
            // ─── Logging ───────────────────────────────────────────────
            {
                key: 'log_level',
                label: 'Log Level',
                type: 'dropdown',
                section: 'Logging',
                options: ['info', 'debug'],
                required: true,
                description: 'Set the logging verbosity for renameinatorr.',
            },
        ],
    },

    {
        key: 'nohl',
        label: 'Nohl',
        fields: [
            // ─── Paths to scan ─────────────────────────────────────────
            {
                key: 'source_dirs',
                label: 'Source Directories',
                type: 'dirlist_options',
                section: 'Paths to scan',
                options: ['scan', 'resolve'],
                default_mode: 'resolve',
                required: true,

                description: 'Directories to scan or resolve for files.',
            },
            {
                key: 'dry_run',
                label: 'Dry Run',
                type: 'check_box',
                description: 'Simulate actions without making changes.',
            },
            // ─── Detection ─────────────────────────────────────────────
            {
                key: 'print_files',
                label: 'Print Files',
                type: 'check_box',
                section: 'Detection',
                description: 'Print file paths during operation.',
            },
            {
                key: 'exclude_profiles',
                label: 'Exclude Profiles',
                type: 'quality_profiles',
                profile_types: ['radarr', 'sonarr'],
                section: 'Detection',
                description:
                    'Nohl leaves movies and series in these quality profiles alone. If one is in none of the picked instances, Nohl stops and replaces nothing.',
            },
            {
                key: 'exclude_movies',
                label: 'Exclude Movies',
                type: 'textarea',
                section: 'Detection',
                description: 'Movies to exclude from processing (one title per line).',
            },
            {
                key: 'exclude_series',
                label: 'Exclude Series',
                type: 'textarea',
                section: 'Detection',
                description: 'Series to exclude from processing (one title per line).',
            },
            // ─── When a non-hardlinked file is found ───────────────────
            {
                key: 'searches',
                label: 'Searches',
                type: 'number',
                section: 'When a non-hardlinked file is found',
                required: true,
                description: 'Number of search operations to perform.',
            },
            // ─── Scope ─────────────────────────────────────────────────
            {
                key: 'instances',
                label: 'Instances',
                type: 'instances',
                section: 'Scope',
                required: true,
                add_posters_option: false,
                instance_types: ['radarr', 'sonarr'],
                // Backend: NohlConfig.instances is List[str].
                valueFormat: 'string',
                description: 'Instances to apply Nohl logic to.',
            },
            // ─── Logging ───────────────────────────────────────────────
            {
                key: 'log_level',
                label: 'Log Level',
                type: 'dropdown',
                section: 'Logging',
                options: ['debug', 'info'],
                required: true,
                description: 'Set the logging verbosity for Nohl module.',
            },
        ],
    },

    {
        key: 'labelarr',
        label: 'Labelarr',
        fields: [
            {
                key: 'dry_run',
                label: 'Dry Run',
                type: 'check_box',
                description: 'Simulate label management actions without making changes.',
            },
            {
                key: 'run_after_tagarr',
                label: 'Run After Tagarr',
                type: 'check_box',
                description:
                    'Labelarr also runs after each Tagarr run that made a change, so a new tag reaches Plex without waiting for the schedule.',
            },
            {
                key: 'mappings',
                label: 'Mappings',
                type: 'object_array',
                displayType: 'labelarr',
                alwaysExpanded: true,

                description:
                    'Choose which Radarr, Sonarr or Lidarr tag becomes which Plex label, and on which Plex instance.',
                fields: [
                    {
                        key: 'app_instance',
                        label: 'App Instance',
                        type: 'dropdown',
                        options_source: 'api_instances',
                        options_filter: ['radarr', 'sonarr', 'lidarr'],
                        required: true,
                        description: 'Select the specific app instance for this mapping.',
                    },
                    {
                        key: 'labels',
                        label: 'Labels',
                        type: 'array',
                        required: true,
                        placeholder: 'Add a label…',
                        description:
                            'Plex labels to apply for this mapping (the *arr tags become these labels).',
                    },
                    {
                        key: 'plex_instances',
                        label: 'Plex Instances',
                        type: 'instances',
                        required: true,
                        instance_types: ['plex'],
                        add_posters_option: false,
                        description: 'List of Plex instances to apply the labels to.',
                    },
                    {
                        key: 'enabled',
                        label: 'Enabled',
                        type: 'check_box',
                        defaultValue: true,
                        description:
                            'Uncheck to pause this mapping without deleting it — disabled mappings are skipped on every run.',
                    },
                ],
            },
            // ─── Logging ───────────────────────────────────────────────
            {
                key: 'log_level',
                label: 'Log Level',
                type: 'dropdown',
                section: 'Logging',
                options: ['debug', 'info'],
                required: true,
                description: 'Set the logging verbosity for labelarr.',
            },
        ],
    },

    {
        key: 'health_checkarr',
        label: 'Health Checkarr',
        fields: [
            // ─── Scope ─────────────────────────────────────────────────
            {
                key: 'instances',
                label: 'Instances',
                type: 'instances',
                section: 'Scope',
                required: true,
                add_posters_option: false,
                instance_types: ['radarr', 'sonarr'],
                // Backend: HealthCheckarrConfig.instances is Optional[List[str]].
                valueFormat: 'string',
                // description: 'Instances to run health checks on.',
            },
            {
                key: 'dry_run',
                label: 'Dry Run',
                type: 'check_box',
                description:
                    'Log what would be deleted from Radarr/Sonarr without actually deleting. Turn off to actually clean up media flagged as removed from TMDB/TVDB.',
            },
            // ─── Logging ───────────────────────────────────────────────
            {
                key: 'log_level',
                label: 'Log Level',
                type: 'dropdown',
                section: 'Logging',
                options: ['info', 'debug'],
                required: true,
                description: 'Set the logging verbosity for health checks.',
            },
        ],
    },

    {
        key: 'queue_cleanarr',
        label: 'Queue Cleanarr',
        fields: [
            {
                key: 'instances',
                label: 'Instances',
                type: 'instances',
                section: 'Scope',
                required: true,
                add_posters_option: false,
                instance_types: ['radarr', 'sonarr', 'lidarr'],
                // Backend: QueueCleanarrConfig.instances is Optional[List[str]].
                valueFormat: 'string',
            },
            {
                key: 'min_age_hours',
                label: 'Minimum Age (hours)',
                type: 'number',
                section: 'Scope',
                required: true,
                min: 0,
                placeholder: '24',
                description:
                    'A download grabbed less than this many hours ago stays in the queue. The time counts from the grab, not from the end of the download. 0 = no wait.',
            },
            {
                key: 'dry_run',
                label: 'Dry Run',
                type: 'check_box',
                description: 'List what would be moved without moving it.',
            },
            {
                key: 'log_level',
                label: 'Log Level',
                type: 'dropdown',
                section: 'Logging',
                options: ['info', 'debug'],
                required: true,
                description: 'Set the logging verbosity for Queue Cleanarr.',
            },
        ],
    },

    {
        key: 'tagarr',
        label: 'Tagarr',
        fields: [
            {
                key: 'instances',
                label: 'Instances',
                type: 'instances',
                section: 'Scope',
                required: true,
                add_posters_option: false,
                instance_types: ['radarr', 'sonarr', 'lidarr'],
                // Backend: TagarrConfig.instances is Optional[List[str]].
                valueFormat: 'string',
            },
            {
                key: 'dry_run',
                label: 'Dry Run',
                type: 'check_box',
                description: 'List the changes without making them.',
            },
            {
                key: 'run_after_import',
                label: 'Run After an Import',
                type: 'check_box',
                description:
                    'Tagarr also runs about two minutes after an import in an instance it tags, when that instance sends CHUB its webhook. For a replaced file the webhook must also fire on a file upgrade: with this on, Settings → Webhooks shows a webhook that CHUB set up as Out of date, and Fix all updates it.',
            },
            {
                key: 'dolby_vision',
                label: 'Dolby Vision layer (fel, mel)',
                type: 'check_box',
                section: 'Tags',
                description:
                    'Radarr only. CHUB opens the Dolby Vision movies to look. These two tags belong to CHUB: it also takes them off a movie that has no file or no such layer in it, even where you set them by hand. Off: they stay as they are.',
            },
            {
                key: 'video_tags',
                label: 'Video Tags',
                type: 'array',
                section: 'Tags',
                suggestions: [
                    'dolby-vision',
                    'hdr10plus',
                    'hdr10',
                    'hlg',
                    'sdr',
                    'hevc',
                    'avc',
                    'av1',
                    'dv-p0',
                    'dv-p1',
                    'dv-p2',
                    'dv-p3',
                    'dv-p4',
                    'dv-p5',
                    'dv-p6',
                    'dv-p7',
                    'dv-p8',
                    'dv-p8-1',
                    'dv-p8-2',
                    'dv-p8-4',
                    'dv-p9',
                    'dv-p10',
                    'dv-p10-0',
                    'dv-p10-1',
                    'dv-p10-2',
                    'dv-p10-4',
                    'dv-p20',
                    'dv-p20-0',
                    'dv-p20-4',
                    'dv-cm2-9',
                    'dv-cm4-0',
                    'dv-fel-brighter',
                ],
                allowCustom: false,
                placeholder: 'Add a video tag…',
                description:
                    'Movies and series. A series gets a tag only when all its files have it. The dv- tags are for movies only: CHUB opens the Dolby Vision movies to look. dv-p8-1 is profile 8.1, dv-cm4-0 is metadata version 4.0, and dv-fel-brighter is a full layer mastered brighter than the picture under it.',
            },
            {
                key: 'audio_tags',
                label: 'Audio Tags',
                type: 'array',
                section: 'Tags',
                suggestions: [
                    'lossless',
                    'lossy',
                    'truehd',
                    'atmos',
                    'dts-x',
                    'dts-hd-ma',
                    'dts',
                    'dd-plus',
                    'dd',
                    'aac',
                    'flac',
                ],
                allowCustom: false,
                placeholder: 'Add an audio tag…',
                description:
                    'Movies, series and artists, by the audio format the app shows for the file. A series or artist gets a tag only when all the files its app lists have it, but lossy when even one is.',
            },
            {
                key: 'release_groups',
                label: 'Release Groups',
                type: 'array',
                section: 'Tags',
                placeholder: 'Add a release group…',
                description:
                    'Movies and series whose files are all from one of these groups get its name as a tag. The log names a group that CHUB found no file from.',
            },
            {
                key: 'tag_prefix',
                label: 'Tag Prefix',
                type: 'text',
                section: 'Tags',
                placeholder: 'e.g. chub-',
                description:
                    'Put in front of the video, audio and release group tags. A tag you take out of these lists comes off again, but only where CHUB added it.',
            },
            {
                key: 'protect_fel',
                label: 'Keep Full Layers (fel)',
                type: 'check_box',
                section: 'Protection',
                description:
                    'Radarr only. CHUB moves every movie with a full layer into the quality profile you pick, so Radarr keeps that file, and moves it back once the layer is gone. After you turn this off, run Tagarr once more with the instance still picked: that run moves the movies back.',
            },
            {
                key: 'fel_profile',
                label: 'Quality Profile',
                type: 'quality_profile',
                profile_types: ['radarr'],
                unpicked_message: 'Pick a profile: without one, no movie is protected.',
                section: 'Protection',
                conditional: { field: 'protect_fel', condition: 'equals', value: true },
                description:
                    'Pick one with Upgrades Allowed turned off in Radarr. A PROPER or REPACK can still replace the file, unless Propers and Repacks is set to Do Not Prefer.',
            },
            {
                key: 'upgrade_listed',
                label: 'Upgrade Listed Movies',
                type: 'check_box',
                section: 'Upgrades',
                description:
                    'Radarr only. CHUB reads a list of movies, and opens each of your Dolby Vision movies to find its layer. A listed movie goes into the quality profile you pick once CHUB knows that its file has no fel or mel layer, so Radarr can replace the file. A movie with no file stays where it is, and CHUB moves none back. A movie that you move out of the profile stays out.',
            },
            {
                key: 'upgrade_list_url',
                label: 'List Address',
                type: 'text',
                section: 'Upgrades',
                conditional: { field: 'upgrade_listed', condition: 'equals', value: true },
                description:
                    'A list in the custom list format of Radarr: a JSON array of TMDB ids, as in [{"id": 603}]. CHUB refuses an address in your own network. The default address is a list of movies that have a disc with a full layer.',
            },
            {
                key: 'upgrade_profile',
                label: 'Upgrade Profile',
                type: 'quality_profile',
                profile_types: ['radarr'],
                wants_upgrades: true,
                unpicked_message: 'Pick a profile: without one, no movie is moved.',
                section: 'Upgrades',
                conditional: { field: 'upgrade_listed', condition: 'equals', value: true },
                description:
                    'Pick a profile that has Upgrades Allowed turned on in Radarr and allows only the releases you want. CHUB starts no search: Radarr replaces the file when it finds such a release. An instance that lacks this profile, or has upgrades off in it, is left alone.',
            },
            { ...PATH_MAPPING_FIELD, section: 'Files' },
            {
                key: 'log_level',
                label: 'Log Level',
                type: 'dropdown',
                section: 'Logging',
                options: ['info', 'debug'],
                required: true,
                description: 'Set the logging verbosity for Tagarr.',
            },
        ],
    },

    {
        key: 'jduparr',
        label: 'Jduparr',
        fields: [
            // ─── Paths to audit ────────────────────────────────────────
            {
                key: 'source_dirs',
                label: 'Source Directories',
                type: 'dirlist',
                section: 'Paths to audit',
                required: true,
                checkWritable: true,

                description:
                    'Directories to scan together for duplicate media files. Duplicates across these directories can be hardlinked.',
            },
            {
                key: 'dry_run',
                label: 'Dry Run',
                type: 'check_box',
                description: 'Simulate duplicate detection without making changes.',
            },
            // ─── jdupes options ────────────────────────────────────────
            {
                key: 'hash_database',
                label: 'Hash Database',
                type: 'text',
                section: 'jdupes options',
                description:
                    'Optional jdupes hash database file path. Leave blank unless you want jdupes to reuse a persistent hash cache.',
            },
            // ─── Logging ───────────────────────────────────────────────
            {
                key: 'log_level',
                label: 'Log Level',
                type: 'dropdown',
                section: 'Logging',
                options: ['debug', 'info'],
                required: true,
                description: 'Set the logging verbosity for jduparr.',
            },
        ],
    },

    {
        key: 'nestarr',
        label: 'Nestarr',
        fields: [
            {
                key: 'library_mappings',
                label: 'Library mappings',
                type: 'object_array',
                displayType: 'nestarr',
                alwaysExpanded: true,
                description:
                    'Map Plex libraries to ARR instances to enable the ARR↔Plex comparison. It checks only mapped libraries — unmapped ones (e.g. Music) are left out. Leave empty to keep it off. The Plex unmatched list, nested and stray-file detection run either way.',
                fields: [
                    {
                        key: 'arr_instance',
                        label: 'ARR Instance',
                        type: 'dropdown',
                        options_source: 'api_instances',
                        options_filter: ['radarr', 'sonarr', 'lidarr'],
                        required: true,
                        description:
                            'Select the Radarr, Sonarr, or Lidarr instance to compare against.',
                    },
                    {
                        key: 'plex_instances',
                        label: 'Plex Instances',
                        type: 'instances',
                        required: true,
                        instance_types: ['plex'],
                        add_posters_option: false,
                        description:
                            'Select Plex instances and the specific libraries to compare against this ARR instance.',
                    },
                ],
            },
            PATH_MAPPING_FIELD,
            // ─── Logging ───────────────────────────────────────────────
            {
                key: 'log_level',
                label: 'Log Level',
                type: 'dropdown',
                section: 'Logging',
                options: ['info', 'debug'],
                required: true,
                description: 'Set the logging verbosity for nest detection.',
            },
        ],
    },

    {
        key: 'poster_cleanarr',
        label: 'Poster Cleanarr',
        // Redesign layout metadata (read only by ModuleSettingsPage when a
        // module defines `sections`). `columns` are the two responsive lanes
        // with their eyebrow labels; `sections` map each `field.section` id to
        // a card, its lane, and how it renders (form vs pass). Bloat/orphan/
        // stale are `pass` cards: their `modeField` renders as the full-width
        // Action row, `enableField` as the header toggle. `modeCollapseAfter`
        // hides options past N behind a "More…" affordance.
        columns: [
            { id: 'left', label: 'Plex metadata', icon: 'dns' },
            { id: 'right', label: 'Asset folders', icon: 'folder' },
        ],
        sections: [
            { id: 'plex_conn', title: 'Plex connection', column: 'left', kind: 'form' },
            {
                id: 'bloat',
                title: 'Bloat pass',
                column: 'left',
                kind: 'pass',
                modeField: 'mode',
                modeCollapseAfter: 3,
                subtitle: "Scans Plex's metadata directory for leftover artwork and acts on it.",
            },
            {
                id: 'sources',
                title: 'Asset sources',
                column: 'right',
                kind: 'form',
                subtitle:
                    "Where your renamed posters live — usually Poster Renamerr's destination. Shared by both passes below.",
            },
            {
                id: 'orphan',
                title: 'Orphan assets',
                column: 'right',
                kind: 'pass',
                enableField: 'orphan_assets_enabled',
                modeField: 'orphan_assets_mode',
            },
            {
                id: 'stale',
                title: 'Stale duplicates',
                column: 'right',
                kind: 'pass',
                enableField: 'stale_duplicates_enabled',
                modeField: 'stale_duplicates_mode',
                note: 'Current copies are always kept — the pass only acts on stale, renamed copies.',
            },
        ],
        fields: [
            {
                key: 'mode',
                label: 'Mode',
                type: 'segmented',
                options: [
                    { value: 'report', label: 'Report' },
                    { value: 'move', label: 'Move' },
                    { value: 'remove', label: 'Remove', danger: true },
                    { value: 'restore', label: 'Restore' },
                    { value: 'clear', label: 'Clear', danger: true },
                    { value: 'nothing', label: 'Nothing' },
                ],
                required: true,
                section: 'bloat',
                description:
                    'Report logs only · Move quarantines (recoverable) · Remove deletes · Restore recovers · Clear empties the restore dir · Nothing skips.',
                helpText:
                    'Report lists only · Move quarantines (recoverable) · Remove deletes · Restore recovers moved · Clear deletes the restore dir · Nothing skips images.',
            },
            {
                key: 'overlays_only',
                label: 'Overlays Only',
                type: 'check_box',
                section: 'bloat',
                description: 'Only touch posters carrying a Kometa overlay tag.',
                helpText:
                    'Only act on files that carry the Kometa overlay EXIF tag. Custom-uploaded posters/art (which lack the tag) are left alone. Safer for Kometa users — files without the marker are skipped, not deleted.',
            },
            {
                key: 'instances',
                label: 'Plex Instance(s)',
                type: 'instances',
                required: true,
                instance_types: ['plex'],
                valueFormat: 'string',
                section: 'plex_conn',
                description:
                    'Scanned for bloat (the first one); supplies the collections Include Collections keeps.',
                helpText:
                    'Plex instance(s) whose metadata directory is scanned for bloat images. The bloat pass uses the first Plex instance selected here. In-use artwork is protected server-wide; to skip a specific library use Exclude Libraries in the Bloat pass. With Include Collections on, the orphan pass also keeps the collection posters of every instance selected here.',
            },
            {
                key: 'excluded_libraries',
                label: 'Exclude Libraries',
                type: 'plex_library_exclude',
                section: 'bloat',
                description: 'Checked libraries are skipped. Leave all off to scan every library.',
                helpText:
                    "Plex libraries to skip in the bloat pass — checked libraries are hidden from the bloat view and never cleaned (handy for Music / Music Videos, whose album art otherwise shows up as '(unknown)'). Safe by design: the in-use protection set stays global, so excluding a library only ever leaves its stale bloat alone — it can never delete a live poster. Empty = every library is scanned. Does not affect the Orphan or Stale-duplicate asset passes.",
            },
            {
                key: 'plex_path',
                label: 'Plex Path',
                type: 'text',
                required: true,
                section: 'plex_conn',
                description: 'Container path to the Plex data directory.',
                helpText:
                    "Path inside the CHUB container that points at your Plex Media Server's data dir " +
                    "— the folder that directly contains 'Metadata/', 'Cache/', 'Plug-in Support/', etc. " +
                    "Typical Docker setup: mount the host's 'Library/Application Support/Plex Media Server/' " +
                    'to /plex and enter /plex here.',
            },
            {
                key: 'use_existing_db',
                label: 'Use Existing Database',
                type: 'check_box',
                section: 'plex_conn',
                advanced: true,
                description: 'Reuse a DB copy less than 2 hours old.',
            },
            {
                key: 'sleep',
                label: 'Sleep Between Operations',
                type: 'number',
                section: 'plex_conn',
                advanced: true,
                description: 'Seconds to wait between operations (default: 60).',
            },
            {
                key: 'timeout',
                label: 'Connection Timeout',
                type: 'number',
                section: 'plex_conn',
                advanced: true,
                description: 'Plex connection timeout in seconds (default: 600).',
            },
            {
                key: 'log_level',
                label: 'Log Level',
                type: 'dropdown',
                options: ['debug', 'info'],
                required: true,
                section: 'plex_conn',
                advanced: true,
                description: 'Set the logging verbosity for poster cleanup.',
            },
            {
                key: 'asset_dirs',
                label: 'Asset Directories',
                type: 'dirlist_dragdrop',
                section: 'sources',
                checkWritable: true,
                description: 'Orphan walks each recursively; Stale reads only its top level.',
                helpText:
                    "Directories scanned by BOTH asset passes below — Orphan and Stale duplicates. Typically poster_renamerr's destination_dir, but you can list any path you want explicitly cleaned — including source dirs or personal folders that the post-rename pass deliberately leaves alone. The Orphan pass walks each recursively; the Stale pass reads only its top level, where Kometa's asset folders and flat files sit. The hidden .chub_orphan_restore subdir is skipped.",
            },
            {
                key: 'orphan_instances',
                label: 'Library Instances',
                type: 'instances',
                instance_types: ['radarr', 'sonarr', 'lidarr'],
                valueFormat: 'string',
                section: 'sources',
                description:
                    'Radarr / Sonarr / Lidarr libraries that define which assets are legitimate.',
                helpText:
                    "Radarr, Sonarr and Lidarr instances whose libraries define which assets are legitimate — used by BOTH passes below. Orphan flags an asset when it matches none of these libraries (by {tmdb-N}/{tvdb-N}/{mbid-…} id or title); Stale uses the Radarr and Sonarr ones to resolve each item's current folder names. Pick at least one: with none selected, an enabled pass stops with an error. Each run refreshes these libraries in CHUB's media cache before comparing. Orphan also counts each Lidarr picked in Poster Renamerr, picked here or not, and is skipped while one can't be read.",
            },
            {
                key: 'orphan_assets_enabled',
                label: 'Enable Orphan Asset Cleanup',
                type: 'check_box',
                sectionToggle: true,
                section: 'orphan',
                description: 'Act on asset files whose title matches no configured library.',
                helpText:
                    "Act on poster files in the Asset Directories that have no parent media in the Library Instances — orphan = asset with no parent media. A file is kept if its {tmdb-N}/{tvdb-N}/{mbid-…} id tag matches the library OR its title matches; it's flagged only when both miss. Use Ignore Titles below to exempt specific posters. (Inverse direction of the Unmatched Assets module, which reports media missing a poster.)",
            },
            {
                key: 'orphan_assets_mode',
                label: 'Orphan Mode',
                type: 'segmented',
                options: [
                    { value: 'report', label: 'Report' },
                    { value: 'move', label: 'Move' },
                    { value: 'remove', label: 'Remove', danger: true },
                ],
                section: 'orphan',
                description:
                    'Report logs · Move quarantines to a recoverable folder · Remove deletes.',
                helpText:
                    'report (log only), move (relocate to a hidden .chub_orphan_restore subdir inside each asset_dir, fully recoverable), remove (permanent delete).',
            },
            {
                key: 'include_collections',
                label: 'Include Collections',
                type: 'check_box',
                section: 'orphan',
                description: 'Treat Plex collection titles as legitimate.',
                helpText:
                    "Treat Plex collection titles as part of the comparison set so collection posters aren't flagged as orphans. The collections are read from every library of the Plex Instance(s) servers each run; with no Plex instance selected, or when one can't be read, the orphan pass stops with an error. Default on.",
            },
            {
                key: 'orphan_ignore_titles',
                label: 'Ignore Titles',
                type: 'textarea',
                section: 'orphan',
                description: 'One title per line — never flagged as orphans.',
                helpText:
                    "Titles to never flag as orphans (one per line), even when they don't match a library entry or carry a stale ID tag. Matched on the same normalized key as the scan, so casing/punctuation/year differences are ignored — e.g. 'The Matrix (1999)' and 'the matrix' are equivalent. Useful for personal or manually-placed posters.",
            },
            {
                key: 'stale_duplicates_enabled',
                label: 'Enable Stale Duplicate Cleanup',
                type: 'check_box',
                sectionToggle: true,
                section: 'stale',
                description:
                    'Find asset folders and files left behind under an old name after a library rename.',
                helpText:
                    'Scans the Asset Directories for Kometa asset folders, and flat-layout files named after a folder, whose {tmdb-N}/{tvdb-N} id matches a live item but whose folder name matches none of the item’s current folder names (one per selected Library Instance; e.g. after a Sonarr/Radarr folder rename). Current copies are always kept. Report lists every non-canonical duplicate; Move and Remove skip one whose current folder or file is not on disk yet, or is only a link to it. A stale folder goes whole, with any file its current folder lacks; Move keeps those in .chub_orphan_restore.',
            },
            {
                key: 'stale_duplicates_mode',
                label: 'Stale Mode',
                type: 'segmented',
                options: [
                    { value: 'report', label: 'Report' },
                    { value: 'move', label: 'Move' },
                    { value: 'remove', label: 'Remove', danger: true },
                ],
                section: 'stale',
                description: 'Report logs · Move to the restore dir (reversible) · Remove deletes.',
                helpText:
                    'report (log only) · move (to the restore dir, reversible) · remove (delete).',
            },
        ],
    },

    {
        key: 'plex_maintenance',
        label: 'Plex Maintenance',
        columns: [
            { id: 'left', label: 'Plex', icon: 'dns' },
            { id: 'right', label: 'Maintenance', icon: 'cleaning_services' },
        ],
        sections: [
            { id: 'plex_conn', title: 'Plex connection', column: 'left', kind: 'form' },
            { id: 'logging', title: 'Logging', column: 'left', kind: 'form' },
            {
                id: 'tasks',
                title: 'Maintenance tasks',
                column: 'right',
                kind: 'form',
                subtitle: 'Select the tasks to run.',
            },
        ],
        fields: [
            // ─── Plex connection ───────────────────────────────────────
            {
                key: 'instances',
                label: 'Plex Instances',
                type: 'instances',
                section: 'plex_conn',
                required: true,
                instance_types: ['plex'],
                valueFormat: 'string',
                description: 'Plex instance to run maintenance tasks against.',
            },
            {
                key: 'plex_path',
                label: 'Plex Path',
                type: 'text',
                section: 'plex_conn',
                required: true,
                description: 'Container path to the Plex data directory.',
                helpText:
                    "Path inside the CHUB container that points at your Plex Media Server's data dir " +
                    '(same value as poster_cleanarr). Required for the PhotoTranscoder cache cleanup.',
            },
            {
                key: 'timeout',
                label: 'Connection Timeout',
                type: 'number',
                section: 'plex_conn',
                description: 'Plex connection timeout in seconds (default: 600).',
            },
            {
                key: 'dry_run',
                label: 'Dry Run',
                type: 'check_box',
                description: 'Log what each task would do without making changes.',
                helpText:
                    'Log what each selected task would do (including which PhotoTranscoder cache files would be deleted) without making any changes.',
            },
            // ─── Maintenance tasks ─────────────────────────────────────
            {
                key: 'empty_trash',
                label: 'Empty Trash',
                type: 'check_box',
                section: 'tasks',
                description: "Purge Plex's internal trash (permanent).",
                helpText:
                    "Purge Plex's internal trash. Permanently deletes items you've already removed.",
            },
            {
                key: 'clean_bundles',
                label: 'Clean Bundles',
                type: 'check_box',
                section: 'tasks',
                description: 'Remove orphaned .bundle folders for media that no longer exists.',
            },
            {
                key: 'optimize_db',
                label: 'Optimize Database',
                type: 'check_box',
                section: 'tasks',
                description: "Run VACUUM on Plex's database. Reclaims space, rebuilds indexes.",
            },
            {
                key: 'photo_transcoder',
                label: 'Clear PhotoTranscoder Cache',
                type: 'check_box',
                section: 'tasks',
                description: "Clear Plex's transcoded-image cache. Plex regenerates on demand.",
            },
            {
                key: 'sleep',
                label: 'Sleep Between Tasks',
                type: 'number',
                section: 'tasks',
                description: 'Seconds to wait between Plex maintenance operations (default: 60).',
            },
            // ─── Logging ───────────────────────────────────────────────
            {
                key: 'log_level',
                label: 'Log Level',
                type: 'dropdown',
                section: 'logging',
                options: ['debug', 'info'],
                required: true,
                description: 'Logging verbosity for Plex maintenance.',
            },
        ],
    },

    {
        key: 'unmatched_assets',
        label: 'Unmatched Assets',
        fields: [
            {
                key: 'log_level',
                label: 'Log Level',
                type: 'dropdown',
                options: ['info', 'debug'],
                required: true,
                description: 'Set the logging verbosity for unmatched asset detection.',
            },
            {
                key: 'ignore_unmonitored',
                label: 'Ignore Unmonitored',
                type: 'check_box',
                description: 'Skip unmonitored media items when scanning for unmatched assets.',
            },
            {
                key: 'instances',
                label: 'Instances',
                type: 'instances',
                required: true,
                add_posters_option: false,
                instance_types: ['radarr', 'sonarr', 'lidarr'],
                // Backend: UnmatchedAssetsConfig.instances is List[str].
                valueFormat: 'string',
                description:
                    'Instances to scan for unmatched assets. A Lidarr adds its artists and albums when it is selected in Poster Renamerr too. Those with an online picture source there count by a file of yours that it uses, else by the picture CHUB last saw in Plex; any it has not seen there count by your files alone.',
            },
            {
                key: 'plex_scope',
                label: 'Plex Libraries (collections)',
                type: 'plex_scope',
                add_posters_option: false,
                match_collections_option: false,
                description:
                    'Report unmatched Plex collections from these libraries (empty = all ' +
                    'enabled libraries of the instance). Leave unset to skip collection reporting.',
            },
            {
                key: 'ignore_folders',
                label: 'Ignore Folders',
                type: 'textarea',
                section: 'Ignore rules',
                description: 'Folder names to skip when scanning (one per line).',
            },
            {
                key: 'ignore_profiles',
                label: 'Ignore Profiles',
                type: 'quality_profiles',
                profile_types: ['radarr', 'sonarr', 'lidarr'],
                none_picked_is_all: true,
                section: 'Ignore rules',
                description:
                    'Skip everything in these quality profiles. A change of profile counts from the next media sync.',
            },
            {
                key: 'ignore_titles',
                label: 'Ignore Titles',
                type: 'textarea',
                section: 'Ignore rules',
                description:
                    'Media titles to skip when scanning (one per line). An artist also skips their albums.',
            },
            {
                key: 'ignore_tags',
                label: 'Ignore Tags',
                type: 'textarea',
                section: 'Ignore rules',
                description: 'Tags to exclude from scanning (one per line).',
            },
            {
                key: 'ignore_collections',
                label: 'Ignore Collections',
                type: 'textarea',
                section: 'Ignore rules',
                description: 'Collection names to exclude from scanning (one per line).',
            },
        ],
    },
];

const CORE_SETTINGS_MODULES = [
    {
        name: 'TMDB',
        key: 'tmdb',
        description:
            'Look up missing TMDB IDs via the TMDB API. Improves poster matching and request links for unmatched assets.',
    },
    {
        name: 'fanart.tv',
        key: 'fanart',
        description:
            'Logos and backgrounds for Asset Renamerr and artist and album pictures for Poster Renamerr, ranked by community likes. Requires your personal fanart.tv API key.',
    },
    {
        name: 'TheAudioDB',
        key: 'audiodb',
        description:
            'Artist pictures and album covers for Poster Renamerr, artist backgrounds for Asset Renamerr. Requires your own API key.',
    },
    {
        name: 'Sync Gdrive',
        key: 'sync_gdrive',
        description: 'Synchronize your Google Drive with CHUB.',
    },
    {
        name: 'Poster Renamerr',
        key: 'poster_renamerr',
        description: 'Automate and configure your poster renaming workflow.',
    },
    {
        name: 'Asset Renamerr',
        key: 'asset_renamerr',
        description:
            'Apply additional artwork — logos, square art, and backgrounds — to Plex or into a Kometa assets directory.',
    },
    {
        name: 'Border Replacerr',
        key: 'border_replacerr',
        description: 'Replace and manage borders for your posters.',
    },
    {
        name: 'Upgradinatorr',
        key: 'upgradinatorr',
        description: 'Send automatic search requests to Radarr/Sonarr/Lidarr instances.',
    },
    {
        name: 'Renameinatorr',
        key: 'renameinatorr',
        description: 'Send rename requests to Sonarr/Radarr instances.',
    },
    {
        name: 'Nohl',
        key: 'nohl',
        description:
            'Find items in your media collection that do not have hardlinks and send requests to Radarr/Sonarr to handle them',
    },
    {
        name: 'Labelarr',
        key: 'labelarr',
        description: 'Sync labels between Radarr/Sonarr -> Plex instances.',
    },
    {
        name: 'Health Checkarr',
        key: 'health_checkarr',
        description: 'Remove Radarr/Sonarr entries that are no longer in sync with TMDb/TVDb',
    },
    {
        name: 'Queue Cleanarr',
        key: 'queue_cleanarr',
        description:
            'Move stuck torrents your library does not need to their post-import category: they leave the Radarr/Sonarr/Lidarr queue and stay in your download client. Everything else is only listed, Usenet and Soulseek downloads included.',
    },
    {
        name: 'Tagarr',
        key: 'tagarr',
        description:
            'Tag movies, series and artists with what their files hold: the Dolby Vision enhancement layer (fel or mel), and the video, audio and release group tags you pick.',
    },
    { name: 'Jduparr', key: 'jduparr', description: 'Find and handle duplicates in your files.' },
    {
        name: 'Nestarr',
        key: 'nestarr',
        description:
            'Detect unmatched media between ARR and Plex, incorrectly nested folders, and stray or misplaced files in Radarr/Sonarr/Lidarr.',
    },
    {
        name: 'Poster Cleanarr',
        key: 'poster_cleanarr',
        description:
            'Prune bloat images, orphaned assets, and stale duplicate folders. ' +
            'Each pass runs independently — choose an action for each one below.',
    },
    {
        name: 'Plex Maintenance',
        key: 'plex_maintenance',
        description:
            'Server-level Plex hygiene: empty trash, clean bundles, optimize database, and clear the PhotoTranscoder cache. ' +
            'Operates on the entire Plex server, independent of the library opt-in.',
    },
    {
        name: 'Unmatched Assets',
        key: 'unmatched_assets',
        description: 'Handle and review assets that couldn\u2019t be matched.',
    },
];

// Extension module blocks spliced in (src/extensions) \u2014 identity on main.
export const SETTINGS_SCHEMA = withExtensionSettingsSchema(CORE_SETTINGS_SCHEMA);
export const SETTINGS_MODULES = withExtensionSettingsModules(CORE_SETTINGS_MODULES);

// Keys of config-only modules (schema `runnable: false`) — they have nothing to
// run/schedule (e.g. the CL2K Maker). Empty on main; extension modules opt in.
// Used to drop them from the Schedule, Notifications, and Dashboard module lists.
export const CONFIG_ONLY_MODULE_KEYS = new Set(
    SETTINGS_SCHEMA.filter(m => m.runnable === false).map(m => m.key)
);
