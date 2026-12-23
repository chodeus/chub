import React, { useMemo, useState } from 'react';
import { Button, SortHeader } from '../../components/ui/index.js';
import { nextSort, sortRows } from '../../utils/tableSort.js';
import { ALL_TYPES, IssueFilter } from './IssueFilter.jsx';
import { MATCH_IN_PLEX, MatchAction, RefreshAction, SCAN_LOCK } from './PlexIssueActions.jsx';

const WARNING = { color: 'text-warning', bg: 'bg-warning/10' };
const ERROR = { color: 'text-error', bg: 'bg-error/10' };
const INFO = { color: 'text-info', bg: 'bg-info/10' };
// Plex's match search is offered for these only
const MATCHABLE = new Set(['movie', 'show']);
// A table with no button and more rows to show than this starts closed
const OPEN_ROWS = 10;
// A table narrower than @4xl stacks each row as a block; from @4xl its columns line up
const CELL = 'px-4 @4xl:table-cell @4xl:py-2.5 @4xl:align-middle';
const TABLE = 'block @4xl:table @4xl:table-fixed w-full text-sm border-t border-border';
const ROW =
    'block @4xl:table-row @max-4xl:py-2.5 border-b border-border-light last:border-0 hover:bg-row-hover transition-colors';
// Two open tables share a row once each half is 64rem wide, unless one needs more for its longest path (wholePathWidth)
const OPEN_WIDTH =
    '@min-[129rem]:basis-[calc(50%-0.375rem)] min-w-[min(100%,var(--whole-path))] grow basis-full';
// A closed table shows no path: two share a row from a 64rem page
const CLOSED_WIDTH = '@5xl:basis-[calc(50%-0.375rem)] grow basis-full';
// rem, mirroring IssueTable's column classes: Instance with the path cell's padding, Library or Action
const INSTANCE = 11;
const COLUMN = 10;
// rem of one path character (mono, text-xs)
const PATH_CHAR = 0.45;
// What a click on a sortable column header sorts by
const SORT_BY = {
    name: issue => issue.name,
    instance: issue => issue.instance,
    library: issue => issue.library_name,
    path: issue => issue.path,
};

const FixAction = ({ issue, locked, onFix }) => (
    <Button
        variant="surface"
        size="small"
        icon="drive_file_move"
        disabled={locked}
        title={locked ? SCAN_LOCK : undefined}
        onClick={() => onFix(issue)}
    >
        Fix
    </Button>
);

const insideParent = ({ parent }) =>
    `Inside ${parent.title}${parent.year ? ` (${parent.year})` : ''}`;

// In page order: the tables that have a button first
const GROUPS = [
    {
        key: 'unmatched_in_plex_video',
        title: 'Unmatched in Plex: films and shows',
        ...ERROR,
        hint: 'Plex found no match. Match searches Plex by the id in the path, or by title if that finds nothing.',
        Action: MatchAction,
    },
    {
        key: 'plex_match_incomplete',
        title: 'Match Incomplete in Plex',
        ...WARNING,
        hint: 'Plex holds the artist under its MusicBrainz id only, and lists it as unmatched. Refresh asks Plex to complete the match.',
        Action: RefreshAction,
    },
    {
        key: 'nested',
        title: 'Nested Folder',
        ...WARNING,
        hint: "Sits inside another title's folder. Fix moves it out so the *arr can detect it.",
        Action: FixAction,
        detail: insideParent,
    },
    {
        key: 'unmatched_in_plex_artist',
        title: 'Unmatched in Plex: artists',
        ...ERROR,
        hint: `Plex found no artist of the name shown: check the album artist tag on the files in its folder, or ${MATCH_IN_PLEX}.`,
    },
    { key: 'arr_not_in_plex', title: 'Not in Plex', ...WARNING },
    { key: 'plex_not_in_arr', title: 'Not in ARR', ...INFO },
    { key: 'stray_folder', title: 'Stray Folder', ...ERROR },
    { key: 'stray_file', title: 'Stray File', ...ERROR },
    {
        key: 'extra_video_in_folder',
        title: 'Extra Video Files',
        ...ERROR,
        files: issue => `Not recorded by ${issue.instance}: ${issue.video_files.join(' · ')}`,
    },
    {
        key: 'missing_file',
        title: 'Missing Files',
        ...ERROR,
        files: issue => `Recorded but not on disk: ${issue.missing_files.join(' · ')}`,
    },
];
const GROUP = Object.fromEntries(GROUPS.map((group, order) => [group.key, { ...group, order }]));

const groupKey = issue => {
    if (issue.type === 'unmatched_in_plex') {
        return MATCHABLE.has(issue.media_type)
            ? 'unmatched_in_plex_video'
            : 'unmatched_in_plex_artist';
    }
    if (issue.suggested_action === 'move' && issue.suggested_path) return 'nested';
    return issue.type;
};

/** The table for a type GROUPS does not list: named after the type, after every listed table. */
const unlistedGroup = issue => {
    const title = issue.type.replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase());
    const group = { key: issue.type, title, order: GROUPS.length, ...ERROR };
    // A type this page does not know (a newer server): listed with no claim about it
    if (!issue.nested) return group;
    // A nesting the scan found no folder to move to: listed, with no Fix
    return {
        ...group,
        hint: "Sits inside another title's folder: move it out so the *arr can detect it.",
        detail: insideParent,
    };
};

/** Issues as tables: each table's title, colours, hint, button, row notes and rows, in page order. */
const groupIssues = issues => {
    const groups = new Map();
    for (const issue of issues) {
        const group = GROUP[groupKey(issue)] || unlistedGroup(issue);
        if (!groups.has(group.key)) groups.set(group.key, { ...group, rows: [] });
        groups.get(group.key).rows.push(issue);
    }
    return [...groups.values()].sort((a, b) => a.order - b.order);
};

/** The table width in rem that fits its longest path at one mono cell per character, beside the Name column's 26%. */
const wholePathWidth = (rows, columns) => {
    const longest = rows.reduce((max, issue) => Math.max(max, issue.path?.length ?? 0), 0);
    return Math.ceil(((INSTANCE + COLUMN * columns + PATH_CHAR * longest) / 0.74) * 10) / 10;
};

const IssueRow = ({ issue, group, withLibrary, hidden, locked, handlers }) => {
    // `detail` is a line under the name, `files` one under the path
    const { Action, detail, files } = group;
    // A nesting keeps the year of the item to move in `nested`
    const year = issue.nested ? issue.nested.year : issue.year;
    return (
        <tr hidden={hidden} className={hidden ? undefined : ROW}>
            <td className={`${CELL} block`}>
                <div className="flex items-baseline gap-2">
                    <span className="font-semibold text-sm text-fg break-words min-w-0">
                        {issue.name}
                    </span>
                    {year ? <span className="font-mono text-xs text-fg-subtle">{year}</span> : null}
                </div>
                {detail && (
                    <div className="mt-0.5 text-xs text-fg-muted break-words">{detail(issue)}</div>
                )}
            </td>
            <td className={`${CELL} inline-block text-sm text-fg-muted break-words`}>
                {issue.instance}
            </td>
            {withLibrary && (
                <td className={`${CELL} inline-block text-sm text-fg-muted break-words`}>
                    {issue.library_name}
                </td>
            )}
            <td className={`${CELL} block`}>
                <div
                    className="font-mono text-xs text-fg-muted break-all @4xl:truncate"
                    title={issue.path || undefined}
                >
                    {issue.path}
                </div>
                {files && (
                    <div className="mt-0.5 text-xs text-fg-muted break-words">{files(issue)}</div>
                )}
            </td>
            {Action && (
                <td className={`${CELL} block @max-4xl:mt-1.5 @4xl:text-right`}>
                    <Action issue={issue} locked={locked} {...handlers} />
                </td>
            )}
        </tr>
    );
};

/** One table: its title, count and hint once, then while open a row per issue that `named` keeps, sorted by the column header clicked. */
const IssueTable = ({ group, named, hidden, open, onToggle, locked, handlers }) => {
    const [sort, setSort] = useState({ key: null, dir: 'asc' });
    const sorted = useMemo(() => sortRows(group.rows, sort, SORT_BY), [group.rows, sort]);
    const kept = sorted.filter(named);
    // Filtered out, a row stays mounted like a closed table's; ahead of the others, so `last:` lands on a row that shows
    const rows = [...sorted.filter(issue => !named(issue)), ...kept];
    const withLibrary = group.rows.some(issue => issue.library_name);
    const columns = [withLibrary, group.Action].filter(Boolean).length;
    const wholePath = `${wholePathWidth(group.rows, columns)}rem`;
    const column = (label, sortKey, className) => (
        <SortHeader
            label={label}
            sortKey={sortKey}
            sort={sort}
            onSort={key => setSort(current => nextSort(current, key))}
            mono
            className={className}
        />
    );
    return (
        <section
            hidden={hidden}
            style={{ '--whole-path': wholePath }}
            className={`@container ${open ? OPEN_WIDTH : CLOSED_WIDTH} bg-surface border border-border rounded-xl overflow-hidden`}
        >
            <h3 className="m-0">
                <button
                    type="button"
                    aria-expanded={open}
                    onClick={onToggle}
                    className="w-full flex items-center gap-3 px-4 py-3 text-left hover:bg-row-hover transition-colors"
                >
                    <span
                        className="material-symbols-outlined text-[18px] text-fg-subtle transition-transform shrink-0"
                        style={{ transform: open ? 'rotate(90deg)' : 'none' }}
                        aria-hidden="true"
                    >
                        chevron_right
                    </span>
                    <span className="font-display text-sm font-semibold text-fg">
                        {group.title}
                    </span>{' '}
                    <span
                        className={`font-mono text-meta font-semibold px-2.5 py-0.5 rounded-full ${group.bg} ${group.color}`}
                    >
                        {kept.length === rows.length
                            ? rows.length
                            : `${kept.length} of ${rows.length}`}
                    </span>
                </button>
            </h3>
            {group.hint && <div className="px-4 pb-3 text-sm text-fg-muted">{group.hint}</div>}
            {/* Closed, the rows stay mounted: a Refresh in flight still gets its answer */}
            <table hidden={!open} className={open ? TABLE : undefined}>
                <thead className="hidden @4xl:table-header-group">
                    <tr className="border-b border-border">
                        {column('Name', 'name', '@4xl:w-[26%]')}
                        {column('Instance', 'instance', '@4xl:w-36')}
                        {withLibrary && column('Library', 'library', '@4xl:w-40')}
                        {column('Path', 'path')}
                        {group.Action && (
                            <th className="px-4 py-2.5 text-right eyebrow @4xl:w-40">Action</th>
                        )}
                    </tr>
                </thead>
                <tbody className="block @4xl:table-row-group">
                    {rows.map(issue => (
                        <IssueRow
                            key={issue.id}
                            issue={issue}
                            group={group}
                            withLibrary={withLibrary}
                            hidden={!named(issue)}
                            locked={locked}
                            handlers={handlers}
                        />
                    ))}
                </tbody>
            </table>
        </section>
    );
};

/** The scan's issues as one table per kind under a filter, two side by side where they fit; a table with no button and many rows starts closed. */
export const IssueTables = ({ issues, locked, handlers }) => {
    const [toggled, setToggled] = useState({});
    const [pickedType, setPickedType] = useState(ALL_TYPES);
    const [query, setQuery] = useState('');
    const groups = useMemo(() => groupIssues(issues), [issues]);
    const needle = query.trim().toLowerCase();
    const named = issue => (issue.name ?? '').toLowerCase().includes(needle);
    // A picked table whose last row left the list shows every table again; a later scan does not pick it back
    if (pickedType !== ALL_TYPES && !groups.some(group => group.key === pickedType)) {
        setPickedType(ALL_TYPES);
    }
    const tables = groups.map(group => {
        const count = group.rows.filter(named).length;
        const hidden = count === 0 || (pickedType !== ALL_TYPES && pickedType !== group.key);
        return { group, count, hidden };
    });
    const clear = () => {
        setPickedType(ALL_TYPES);
        setQuery('');
    };
    return (
        <div className="@container">
            <IssueFilter
                types={tables.map(({ group, count }) => ({
                    value: group.key,
                    label: group.title,
                    count,
                }))}
                type={pickedType}
                onType={setPickedType}
                query={query}
                onQuery={setQuery}
            />
            {tables.every(table => table.hidden) && (
                <p className="flex flex-wrap items-center gap-3 text-sm text-fg-muted">
                    No issue matches the filter.
                    <Button variant="surface" size="small" onClick={clear}>
                        Clear filter
                    </Button>
                </p>
            )}
            <div className="flex flex-wrap items-start gap-3">
                {tables.map(({ group, count, hidden }) => {
                    const startsOpen = Boolean(group.Action) || count <= OPEN_ROWS;
                    const open = toggled[group.key] ?? startsOpen;
                    return (
                        <IssueTable
                            key={group.key}
                            group={group}
                            named={named}
                            hidden={hidden}
                            open={open}
                            onToggle={() => setToggled(prev => ({ ...prev, [group.key]: !open }))}
                            locked={locked}
                            handlers={handlers}
                        />
                    );
                })}
            </div>
        </div>
    );
};
