const SELECT_CLS =
    'h-11 rounded-[9px] bg-surface border border-border text-fg-muted text-dense px-3 cursor-pointer outline-none focus:border-primary';

const TYPES = [
    ['movie', 'Movies'],
    ['show', 'Shows'],
    ['season', 'Seasons'],
    ['collection', 'Collections'],
];
const IMAGE_TYPES = [
    ['artwork', 'All additional artwork'],
    ['logo', 'Logos'],
    ['background', 'Backgrounds'],
    ['squareart', 'Square art'],
];
const SEARCH_HELP =
    'Matches titles and filename text; * is a wildcard (shaun*, *1952).\n' +
    'IDs also work: tmdb:12345, tvdb:12345, tt0012345, or a bare numeric id\n' +
    '(matched against TMDB and TVDB), plus filename tags like {tmdb-12345}.';

const named = names => names.map(name => [name, name]);

const FilterSelect = ({ label, all, options, value, onChange }) => (
    <select value={value} onChange={onChange} className={SELECT_CLS} aria-label={label}>
        <option value="">{all}</option>
        {options.map(([key, text]) => (
            <option key={key} value={key}>
                {text}
            </option>
        ))}
    </select>
);

/** The Assets page's search field and filters. */
export const AssetFilters = ({
    query,
    onQueryChange,
    values,
    onOwnerChange,
    onTypeChange,
    onStyleChange,
    onImageTypeChange,
    owners,
    styles,
}) => (
    <div className="flex flex-wrap items-center gap-3">
        <div className="flex-1 min-w-[240px] flex items-center gap-2.5 h-11 px-3.5 rounded-[10px] bg-surface border border-border focus-within:border-primary transition-colors">
            <span className="material-symbols-outlined text-[18px] text-fg-subtle">search</span>
            <input
                value={query}
                onChange={e => onQueryChange(e.target.value)}
                placeholder="Search by title, filename or ID…"
                className="flex-1 min-w-0 bg-transparent border-0 outline-none text-sm text-fg placeholder:text-fg-subtle"
                aria-label="Search posters"
            />
            <span
                className="material-symbols-outlined text-[16px] text-fg-subtle cursor-help"
                title={SEARCH_HELP}
                aria-label="Search syntax help"
            >
                help
            </span>
        </div>
        <FilterSelect
            label="Owner"
            all="Owner: All"
            options={named(owners)}
            value={values.owner}
            onChange={onOwnerChange}
        />
        <FilterSelect
            label="Type"
            all="Type: All"
            options={TYPES}
            value={values.type}
            onChange={onTypeChange}
        />
        <FilterSelect
            label="Style"
            all="Style: All"
            options={[...named(styles), ['other', 'Other']]}
            value={values.style}
            onChange={onStyleChange}
        />
        <FilterSelect
            label="Image type"
            all="Posters"
            options={IMAGE_TYPES}
            value={values.imageType}
            onChange={onImageTypeChange}
        />
    </div>
);
