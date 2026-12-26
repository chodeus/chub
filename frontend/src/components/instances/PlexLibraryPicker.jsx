import { Button } from '../ui/button/Button';

/** Which Plex libraries CHUB may use; `draft` is the card's useLibraryDraft. */
export const PlexLibraryPicker = ({ plexLibraries, draft, onFetch, onSave, isSaving }) => (
    <div>
        <div className="flex items-center gap-2 mb-1.5">
            <span className="eyebrow">Libraries</span>
            {onFetch && (
                <button
                    type="button"
                    onClick={onFetch}
                    className="text-fg-subtle hover:text-fg text-xs"
                    title="Refresh libraries"
                    aria-label="Refresh libraries"
                >
                    ↺
                </button>
            )}
        </div>
        {plexLibraries && plexLibraries.length > 0 ? (
            <>
                <p className="text-meta text-fg-subtle mb-1.5">
                    Only enabled libraries appear elsewhere in CHUB. Tick the libraries to expose,
                    then Save.
                </p>
                <div className="flex flex-wrap gap-1.5">
                    {plexLibraries.map(lib => {
                        const title = typeof lib === 'string' ? lib : lib.title;
                        const type = typeof lib === 'string' ? null : lib.type;
                        const on = draft.isTicked(title);
                        return (
                            <button
                                type="button"
                                key={`${title}-${type}`}
                                aria-pressed={on}
                                onClick={() => draft.toggle(title)}
                                className={`inline-flex items-center gap-1.5 px-2 py-0.5 rounded-[5px] text-xs border transition-colors ${
                                    on
                                        ? 'bg-primary/15 border-primary text-fg'
                                        : 'bg-surface-inset border-border text-fg-muted hover:border-primary'
                                }`}
                            >
                                <span
                                    aria-hidden="true"
                                    className={`material-symbols-outlined text-[14px] leading-none ${
                                        on ? 'text-primary' : 'text-fg-subtle'
                                    }`}
                                >
                                    {on ? 'check_box' : 'check_box_outline_blank'}
                                </span>
                                <span>{title}</span>
                                {type && <span className="text-fg-subtle">{type}</span>}
                            </button>
                        );
                    })}
                </div>
                <div className="flex items-center gap-2 mt-2">
                    <Button
                        size="small"
                        variant="primary"
                        disabled={!draft.isDirty || isSaving}
                        onClick={() => onSave && onSave(draft.tickedTitles())}
                    >
                        {isSaving ? 'Saving…' : 'Save'}
                    </Button>
                    {draft.isDirty && (
                        <span className="text-meta text-warning">Unsaved changes</span>
                    )}
                </div>
            </>
        ) : (
            <button
                type="button"
                onClick={onFetch}
                className="inline-flex items-center min-h-11 text-xs text-fg-subtle hover:text-fg underline underline-offset-2"
            >
                Load libraries
            </button>
        )}
    </div>
);
