import React, { useState } from 'react';
import PropTypes from 'prop-types';
import { IconButton } from '../../components/ui/index.js';
import { mediaAPI } from '../../utils/api/media.js';
import { formatDate } from '../../utils/datetime.js';
import { musicBrainzUrl } from '../../utils/musicBrainz.js';

const POSTER_W = 58;
const POSTER_H = 86;
// Diagonal-stripe placeholder mirroring the mock's missing-poster affordance.
const POSTER_STRIPES = 'repeating-linear-gradient(135deg,#221c45 0 6px,#1c1740 6px 12px)';

// genre/tags are stored as JSON-array TEXT (e.g. '["Action","Crime"]'). Parse
// to a clean array; tolerate a plain string or already-parsed array.
function parseJsonList(value) {
    if (Array.isArray(value)) return value.filter(Boolean);
    if (typeof value !== 'string' || !value.trim()) return [];
    try {
        const parsed = JSON.parse(value);
        return Array.isArray(parsed) ? parsed.filter(Boolean) : [value];
    } catch {
        return [value];
    }
}

// Colour the instance dot by service so a row reads at a glance.
function instanceDotColor(name) {
    const n = (name || '').toLowerCase();
    if (n.includes('radarr')) return 'var(--service-radarr)';
    if (n.includes('sonarr')) return 'var(--service-sonarr)';
    if (n.includes('lidarr')) return 'var(--service-lidarr)';
    if (n.includes('plex')) return 'var(--service-plex)';
    return 'var(--text-tertiary)';
}

function externalLinksOf(item) {
    const tmdbPath = item.asset_type === 'movie' ? 'movie' : 'tv';
    return [
        item.tmdb_id &&
            item.asset_type !== 'artist' && {
                label: 'TMDB',
                value: item.tmdb_id,
                href: `https://www.themoviedb.org/${tmdbPath}/${item.tmdb_id}`,
            },
        item.tvdb_id && {
            label: 'TVDB',
            value: item.tvdb_id,
            href: `https://thetvdb.com/dereferrer/series/${item.tvdb_id}`,
        },
        item.imdb_id && {
            label: 'IMDb',
            value: item.imdb_id,
            href: `https://www.imdb.com/title/${item.imdb_id}`,
        },
        item.musicbrainz_id && {
            label: 'MusicBrainz',
            value: item.musicbrainz_id,
            href: musicBrainzUrl(item),
        },
    ].filter(Boolean);
}

function PosterThumb({ mediaId }) {
    const [errored, setErrored] = useState(false);
    const src = mediaAPI.getPosterUrl(mediaId);
    if (errored || !src) {
        return (
            <div
                className="flex-none flex items-center justify-center rounded-[7px] border border-border"
                style={{ width: POSTER_W, height: POSTER_H, background: POSTER_STRIPES }}
            >
                <span className="material-symbols-outlined text-fg-muted text-[18px]">image</span>
            </div>
        );
    }
    return (
        <img
            src={src}
            alt=""
            loading="lazy"
            onError={() => setErrored(true)}
            className="flex-none rounded-[7px] object-cover border border-border bg-surface-inset"
            style={{ width: POSTER_W, height: POSTER_H }}
        />
    );
}

PosterThumb.propTypes = {
    mediaId: PropTypes.oneOfType([PropTypes.number, PropTypes.string]),
};

/** One search result on the Library page. */
export const MediaResultCard = ({ item, onDelete }) => {
    const externalLinks = externalLinksOf(item);
    const genres = parseJsonList(item.genre);
    const tags = parseJsonList(item.tags);
    const runtime =
        item.runtime != null && item.runtime > 0
            ? item.runtime >= 60
                ? `${Math.floor(item.runtime / 60)}h ${item.runtime % 60}m`
                : `${item.runtime}m`
            : null;
    const meta = [
        item.parent_title && {
            key: 'artist',
            node: <span className="text-fg">{item.parent_title}</span>,
        },
        item.asset_type && {
            key: 'type',
            node: <span className="capitalize text-fg-muted">{item.asset_type}</span>,
        },
        item.instance_name && {
            key: 'inst',
            node: (
                <span className="flex items-center gap-1.5">
                    <span
                        className="w-1.5 h-1.5 rounded-full"
                        style={{
                            background: instanceDotColor(item.instance_name),
                        }}
                    />
                    {item.instance_name}
                </span>
            ),
        },
        item.rating != null && {
            key: 'rating',
            node: <span className="text-warning">★ {item.rating}</span>,
        },
        runtime && { key: 'runtime', node: <span>{runtime}</span> },
        item.studio && {
            key: 'studio',
            node: <span>{item.studio}</span>,
        },
        item.language && {
            key: 'lang',
            node: <span className="uppercase">{item.language}</span>,
        },
    ].filter(Boolean);
    return (
        <div className="group flex gap-4 p-3.5 rounded-xl bg-surface border border-border hover:border-border-strong transition-colors">
            <PosterThumb mediaId={item.id} />
            <div className="flex-1 min-w-0">
                <div className="flex items-start justify-between gap-3">
                    <div className="flex items-baseline gap-2.5 flex-wrap min-w-0">
                        <span className="font-display text-base font-semibold text-fg">
                            {item.title}
                        </span>
                        {item.year && (
                            <span className="font-mono text-xs text-fg-subtle">{item.year}</span>
                        )}
                        {item.season_number != null && (
                            <span className="font-mono text-micro px-[7px] py-0.5 rounded-[5px] bg-primary/15 text-source-cl2k">
                                {item.season_number === 0
                                    ? 'Specials'
                                    : `Season ${item.season_number}`}
                            </span>
                        )}
                    </div>
                    <div className="flex items-center gap-1.5 shrink-0">
                        <span
                            className={`font-mono text-micro font-semibold px-[9px] py-[3px] rounded-full ${
                                item.matched
                                    ? 'bg-success/15 text-success'
                                    : 'bg-warning/15 text-warning'
                            }`}
                        >
                            {item.matched ? 'MATCHED' : 'UNMATCHED'}
                        </span>
                        <IconButton
                            icon="delete"
                            aria-label="Delete"
                            variant="ghost"
                            className="pointer-fine:opacity-0 pointer-fine:group-hover:opacity-100 focus-visible:opacity-100 transition-opacity"
                            onClick={onDelete}
                        />
                    </div>
                </div>

                {meta.length > 0 && (
                    <div className="flex items-center gap-2.5 flex-wrap mt-1.5 font-mono text-meta text-fg-data">
                        {meta.map((m, i) => (
                            <React.Fragment key={m.key}>
                                {i > 0 && <span className="text-fg-dim">·</span>}
                                {m.node}
                            </React.Fragment>
                        ))}
                    </div>
                )}

                {genres.length > 0 && (
                    <div className="text-dense text-fg-subtle mt-1.5">{genres.join(' · ')}</div>
                )}

                {externalLinks.length > 0 && (
                    <div className="flex items-center gap-1.5 flex-wrap mt-2">
                        {externalLinks.map(link => (
                            <a
                                key={link.label}
                                href={link.href}
                                target="_blank"
                                rel="noopener noreferrer"
                                className="font-mono text-meta px-2 py-0.5 rounded-[5px] bg-surface-inset text-accent hover:text-source-cl2k transition-colors no-underline"
                            >
                                {link.label} {link.value}
                            </a>
                        ))}
                    </div>
                )}

                {tags.length > 0 && (
                    <div className="flex items-center gap-1.5 flex-wrap mt-2">
                        {tags.map(tag => (
                            <span
                                key={tag}
                                className="font-mono text-meta px-2 py-0.5 rounded-[5px] bg-surface-inset text-fg-subtle"
                            >
                                {tag}
                            </span>
                        ))}
                    </div>
                )}

                {item.media_file && (
                    <div className="font-mono text-meta text-fg-subtle mt-2 truncate">
                        {item.media_file}
                    </div>
                )}
                {item.folder && !item.media_file && (
                    <div className="font-mono text-meta text-fg-subtle mt-2 truncate">
                        {item.folder}
                    </div>
                )}
                {item.created_at && (
                    <div className="text-meta text-fg-subtle mt-1.5">
                        Added {formatDate(item.created_at)}
                    </div>
                )}
            </div>
        </div>
    );
};

MediaResultCard.propTypes = {
    item: PropTypes.object.isRequired,
    onDelete: PropTypes.func.isRequired,
};
