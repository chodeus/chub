/** Assets → Border Replacerr: one card per saved Plex rule, with a button that previews it. */
import React from 'react';
import { Link } from 'react-router';

import { Button } from '../../components/ui/index.js';
import { ColorSwatches } from '../../components/fields/features/shared';
import { keyedByValue } from '../../utils/keyedByValue.js';

const SETTINGS_LINK = (
    <Link to="/settings/modules" className="text-accent hover:underline">
        Module Settings → Border Replacerr
    </Link>
);

export const BorderRulesSection = ({ rules, previewing, onPreview }) => {
    if (!rules.length) {
        return (
            <section className="p-4 bg-surface border border-dashed border-border rounded-xl">
                <p className="text-dense text-fg-subtle">
                    No Plex rules. Add label, genre or collection rules in {SETTINGS_LINK}.
                </p>
            </section>
        );
    }
    return (
        <section>
            <div className="mb-3">
                <h2 className="font-display text-heading font-semibold text-fg">Plex rules</h2>
                <p className="text-sm text-fg-subtle mt-1 max-w-2xl">
                    The first rule that applies to a poster wins. Rules are edited in{' '}
                    {SETTINGS_LINK}. Preview draws a rule on the film and series samples below,
                    matching or not; seasons with their own border mode keep it.
                </p>
            </div>
            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                {keyedByValue(rules, r => `${r.name}|${r.match}|${r.value}`).map(
                    ({ key, item: rule, index }) => (
                        <RuleCard
                            key={key}
                            rule={rule}
                            active={previewing === index}
                            onPreview={() => onPreview(previewing === index ? null : index)}
                        />
                    )
                )}
            </div>
        </section>
    );
};

const RuleCard = ({ rule, active, onPreview }) => {
    const mode = rule.mode || 'include';
    const colors = Array.isArray(rule.colors) ? rule.colors : [];
    return (
        <div
            className={`p-3 bg-surface border rounded-xl flex flex-col gap-2 ${active ? 'border-primary' : 'border-border'}`}
        >
            <div className="flex items-center justify-between gap-2">
                <span className="font-medium text-fg text-sm truncate">{rule.name}</span>
                <span className="text-xs text-fg-subtle shrink-0">{mode}</span>
            </div>
            <span className="text-xs text-fg-muted truncate">
                {rule.match || 'label'}: {rule.value}
            </span>
            {mode === 'skip' ? (
                <span className="text-xs text-fg-subtle">Left as the source poster</span>
            ) : (
                <>
                    <div className="flex items-center justify-between gap-2">
                        {colors.length ? (
                            <ColorSwatches colors={colors} size="sm" maxDisplay={4} />
                        ) : (
                            <span className="text-xs text-fg-subtle">Border removed</span>
                        )}
                        <span className="text-xs text-fg-subtle">
                            {rule.width == null ? 'Border Width' : `${rule.width}px`}
                        </span>
                    </div>
                    <Button
                        variant={active ? 'primary' : 'secondary'}
                        size="small"
                        onClick={onPreview}
                        aria-pressed={active}
                    >
                        {active ? 'Stop preview' : 'Preview'}
                    </Button>
                </>
            )}
        </div>
    );
};

export default BorderRulesSection;
