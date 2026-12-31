import React, { useCallback, useState } from 'react';

import { cl2kMakerAPI } from '../../utils/api/cl2k_maker.js';
import SegmentedControl from '../../components/ui/SegmentedControl.jsx';
import { normalizeKind } from './cl2kHelpers.js';

const KIND_OPTIONS = [
    { value: 'movie', label: 'Movie' },
    { value: 'show', label: 'Show' },
    { value: 'collection', label: 'Collection' },
];

// Accepts a bare id, an explicit `tvdb:<id>` tag, or a TMDB / TVDB / IMDB url.
// Returns {source, id} where source is 'tmdb' (resolve not needed) or
// 'tvdb_id' / 'imdb_id' (needs resolve), or {error} for a recognised-but-
// unusable input (a slug-only thetvdb.com URL carries no numeric id).
const parsePastedId = raw => {
    const s = (raw || '').trim();
    if (!s) return null;
    const imdb = s.match(/(tt\d{6,})/i);
    if (imdb) return { source: 'imdb_id', id: imdb[1] };
    const tmdbUrl = s.match(/themoviedb\.org\/(movie|tv|collection)\/(\d+)/i);
    if (tmdbUrl) return { source: 'tmdb', id: tmdbUrl[2], type: normalizeKind(tmdbUrl[1]) };
    // Explicit tvdb tag: `tvdb:413715`, `tvdb-413715`, `tvdb 413715`, `tvdb_id=413715`.
    const tvdbTag = s.match(/^tvdb(?:_id)?[\s:=-]+(\d+)$/i);
    if (tvdbTag) return { source: 'tvdb_id', id: tvdbTag[1] };
    if (/thetvdb\.com/i.test(s)) {
        // Numeric TVDB url forms only: ?id=/&seriesid=, or /series|/movies/<digits>.
        // Modern slug urls (/series/<name>) carry no number — flag those so the
        // caller can tell the user to paste the numeric Series ID instead.
        const tvdbUrl = s.match(/(?:[?&](?:id|seriesid)=|\/(?:series|movies)\/)(\d+)/i);
        if (tvdbUrl) return { source: 'tvdb_id', id: tvdbUrl[1] };
        return { error: 'tvdb_slug' };
    }
    if (/^\d+$/.test(s)) return { source: 'tmdb', id: s };
    return null;
};

// Fetch TMDB external ids for a picked title and merge tvdb_id/imdb_id in where
// they're not already set, so filenames/matching are right without manual entry.
// Collections have no external ids; a lookup failure leaves the item untouched.
const withExternalIds = async base => {
    // Any id will do — the endpoint resolves tvdb/imdb to a tmdb id itself.
    if (base?.kind === 'collection') return base;
    if (!base?.tmdb_id && !base?.tvdb_id && !base?.imdb_id) return base;
    if (base.tvdb_id && base.imdb_id) return base;
    try {
        const resp = await cl2kMakerAPI.externalIds(base.tmdb_id, base.kind, {
            tvdbId: base.tvdb_id,
            imdbId: base.imdb_id,
        });
        const ext = resp?.data || {};
        return {
            ...base,
            tvdb_id: base.tvdb_id ?? (ext.tvdb_id || null),
            imdb_id: base.imdb_id ?? (ext.imdb_id || null),
        };
    } catch {
        return base;
    }
};

export const TitlePicker = ({ onPick, toast }) => {
    const [kind, setKind] = useState('movie');
    const [query, setQuery] = useState('');
    const [results, setResults] = useState([]);
    const [searching, setSearching] = useState(false);
    const [paste, setPaste] = useState('');
    const [resolving, setResolving] = useState(false);
    const [picking, setPicking] = useState(false);

    const runSearch = useCallback(
        async e => {
            e?.preventDefault();
            if (!query.trim()) return;
            setSearching(true);
            try {
                const resp = await cl2kMakerAPI.search(query.trim(), kind);
                setResults(resp?.data?.results || []);
            } catch (err) {
                toast.error(err.message || 'Search failed');
            } finally {
                setSearching(false);
            }
        },
        [query, kind, toast]
    );

    const pickResult = useCallback(
        async r => {
            const title = r.title || r.name || '';
            const dateStr = r.release_date || r.first_air_date || '';
            const base = {
                tmdb_id: r.id,
                kind,
                title,
                year: dateStr ? Number(dateStr.slice(0, 4)) : null,
                tvdb_id: null,
                imdb_id: null,
            };
            setPicking(true);
            try {
                // Auto-populate tvdb_id/imdb_id from TMDB so filenames match the
                // library; the manual "Edit IDs" editor stays as the fallback.
                onPick(await withExternalIds(base));
            } finally {
                setPicking(false);
            }
        },
        [kind, onPick]
    );

    const runPaste = useCallback(async () => {
        const parsed = parsePastedId(paste);
        if (parsed?.error === 'tvdb_slug') {
            toast.error(
                "TheTVDB page URLs use a name slug, not a number. Open the page and paste the numeric 'Series ID' shown there, type tvdb:<id>, or search by title above."
            );
            return;
        }
        if (!parsed) {
            toast.error('Could not parse an ID or URL');
            return;
        }
        setResolving(true);
        try {
            const pasteKind = parsed.type || kind;
            let tmdbId = parsed.source === 'tmdb' ? Number(parsed.id) : null;
            if (!tmdbId) {
                const resp = await cl2kMakerAPI.resolve(parsed.id, parsed.source, pasteKind);
                tmdbId = resp?.data?.tmdb_id;
            }
            const tvdbId = parsed.source === 'tvdb_id' ? Number(parsed.id) : null;
            const imdbId = parsed.source === 'imdb_id' ? parsed.id : null;
            // No TMDB entry is cross-linked to this external id (common for smaller
            // TVDB-keyed shows)? Open the builder anyway with the id set — Plex /
            // fanart art and the Edit IDs panel still work — instead of dead-ending.
            if (!tmdbId) {
                toast.info(
                    'No TMDB entry is linked to that id — opened with the ID set. Search by title above, or add a title in Edit IDs.'
                );
            }
            const base = {
                tmdb_id: tmdbId ? Number(tmdbId) : null,
                kind: pasteKind,
                title: '',
                year: null,
                tvdb_id: tvdbId,
                imdb_id: imdbId,
            };
            // Fill in whichever of tvdb/imdb the paste didn't already supply; the
            // blank title is resolved by the title-backfill effect once the item is
            // set (covers paste, Edit IDs and deep links uniformly).
            onPick(await withExternalIds(base));
        } catch (err) {
            toast.error(err.message || 'Resolve failed');
        } finally {
            setResolving(false);
        }
    }, [paste, kind, onPick, toast]);

    const inputCls =
        'flex-1 min-w-0 h-[42px] px-3.5 rounded-lg bg-surface-inset border border-border text-fg text-sm outline-none focus:border-primary transition-colors placeholder:text-fg-subtle';

    return (
        <section
            className="mt-6 mx-auto w-full max-w-[640px] bg-surface border border-border rounded-xl p-5"
            style={{ boxShadow: '0 2px 16px -8px rgba(0,0,0,.6)' }}
        >
            <h2 className="font-display text-heading font-semibold text-fg mb-3.5">Pick a title</h2>

            <div className="mb-3.5">
                <SegmentedControl
                    size="sm"
                    ariaLabel="Title kind"
                    options={KIND_OPTIONS}
                    value={kind}
                    onChange={setKind}
                />
            </div>

            <form onSubmit={runSearch} className="flex gap-2 mb-1.5">
                <input
                    type="text"
                    value={query}
                    onChange={e => setQuery(e.target.value)}
                    placeholder="Search TMDB by title…"
                    className={inputCls}
                />
                <button
                    type="submit"
                    disabled={searching}
                    className="h-[42px] px-[18px] rounded-lg bg-primary text-on-color font-display text-dense font-semibold hover:bg-primary-strong disabled:opacity-60 transition"
                >
                    {searching ? 'Searching…' : 'Search'}
                </button>
            </form>
            <p className="text-meta text-fg-subtle mb-3">
                Try: dune, severance, shogun, oppenheimer…
            </p>

            {results.length > 0 && (
                <div className="border border-border rounded-lg overflow-hidden mb-4 max-h-80 overflow-y-auto">
                    {results.map(r => {
                        const title = r.title || r.name || '(untitled)';
                        const date = r.release_date || r.first_air_date || '';
                        return (
                            <button
                                key={r.id}
                                type="button"
                                onClick={() => pickResult(r)}
                                disabled={picking}
                                className={`w-full text-left px-3.5 py-2.5 flex items-center justify-between gap-3 border-b border-border-light last:border-0 hover:bg-row-hover transition-colors ${
                                    picking ? 'opacity-60 cursor-wait' : ''
                                }`}
                            >
                                <span className="text-sm text-fg truncate">{title}</span>
                                <span className="font-mono text-meta text-fg-subtle shrink-0">
                                    {date ? date.slice(0, 4) : '—'} · #{r.id}
                                </span>
                            </button>
                        );
                    })}
                </div>
            )}

            <div className="border-t border-border pt-3.5">
                <p className="text-dense text-fg-subtle mb-2.5">
                    …or paste a TMDB / TVDB / IMDB ID or URL
                </p>
                <div className="flex gap-2">
                    <input
                        type="text"
                        value={paste}
                        onChange={e => setPaste(e.target.value)}
                        placeholder="e.g. 603, tt0133093, tvdb:413715, or a TMDB/TVDB URL"
                        className={`${inputCls} h-10 font-mono text-dense`}
                    />
                    <button
                        type="button"
                        onClick={runPaste}
                        disabled={resolving}
                        className="h-10 px-4 rounded-lg bg-surface-inset border border-border text-fg-muted text-dense font-semibold hover:bg-row-hover hover:text-fg disabled:opacity-60 transition"
                    >
                        {resolving ? 'Resolving…' : 'Use ID'}
                    </button>
                </div>
            </div>
        </section>
    );
};

export const IdEditor = ({ item, onItemChange }) => {
    const numOrNull = v => (String(v).trim() === '' ? null : Number(v));
    // A pasted IMDb link becomes the id it holds.
    const imdbOrNull = v => {
        const pasted = parsePastedId(v);
        return pasted?.source === 'imdb_id' ? pasted.id : v.trim() || null;
    };
    const inputCls = 'flex-1 bg-surface border border-border rounded px-2 py-1 text-sm text-fg';
    const row = (lbl, el) => (
        <label className="flex items-center gap-2 text-sm text-fg-muted">
            <span className="w-16 shrink-0">{lbl}</span>
            {el}
        </label>
    );
    return (
        <div className="mt-3 pt-3 border-t border-border-light flex flex-col gap-2">
            <p className="text-xs text-fg-subtle">
                Set the ids that match your library — only the ids you fill get written to the
                filename. For a TVDB-only title (no TMDB entry), clear TMDB and add TVDB/IMDB.
            </p>
            {row(
                'Title',
                <input
                    type="text"
                    value={item.title || ''}
                    onChange={e => onItemChange({ title: e.target.value })}
                    className={inputCls}
                />
            )}
            {row(
                'Year',
                <input
                    type="number"
                    value={item.year ?? ''}
                    onChange={e => onItemChange({ year: numOrNull(e.target.value) })}
                    className={inputCls}
                />
            )}
            {row(
                'TMDB',
                <input
                    type="number"
                    value={item.tmdb_id ?? ''}
                    placeholder="(none)"
                    onChange={e => onItemChange({ tmdb_id: numOrNull(e.target.value) })}
                    className={inputCls}
                />
            )}
            {row(
                'TVDB',
                <input
                    type="number"
                    value={item.tvdb_id ?? ''}
                    placeholder="(none)"
                    onChange={e => onItemChange({ tvdb_id: numOrNull(e.target.value) })}
                    className={inputCls}
                />
            )}
            {row(
                'IMDB',
                <input
                    type="text"
                    value={item.imdb_id || ''}
                    placeholder="tt…"
                    onChange={e => onItemChange({ imdb_id: imdbOrNull(e.target.value) })}
                    className={inputCls}
                />
            )}
            {item.imdb_id && !/\btt\d/i.test(item.imdb_id) && (
                <p role="status" className="text-xs text-warning">
                    Not an IMDb id (tt and digits), so it stays out of the filename.
                </p>
            )}
        </div>
    );
};
