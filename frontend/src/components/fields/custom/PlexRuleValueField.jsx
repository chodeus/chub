/** A Plex border rule's value: free text, suggesting what Plex has for the row's match. */
import React, { useEffect, useState } from 'react';
import { FieldRow, InputBase } from '../primitives';
import { borderReplacerrAPI } from '../../../utils/api/border_replacerr.js';

export const PlexRuleValueField = ({
    field,
    value,
    onChange,
    rowData = null,
    disabled = false,
    highlightInvalid = false,
    errorMessage = null,
}) => {
    const match = rowData?.match || 'label';
    const [answer, setAnswer] = useState({ match: null, values: [], failed: false });
    useEffect(() => {
        const controller = new AbortController();
        borderReplacerrAPI
            .fetchRuleValues(match, { signal: controller.signal })
            .then(resp => ({ match, values: resp?.data?.values || [], failed: false }))
            .catch(() => ({ match, values: [], failed: true }))
            .then(next => {
                if (!controller.signal.aborted) setAnswer(next);
            });
        return () => controller.abort();
    }, [match]);
    // Until this match's answer lands, the last one is another match's.
    const current = answer.match === match;
    const values = current ? answer.values : [];
    const inputId = field.id || `field-${field.key}`;
    const listId = `${inputId}-plex-values`;

    return (
        <FieldRow
            htmlFor={inputId}
            label={field.label}
            required={field.required}
            helpText={field.helpText}
            description={field.description}
            error={errorMessage}
            invalid={highlightInvalid}
        >
            <InputBase
                id={inputId}
                name={field.key}
                value={value}
                list={listId}
                placeholder={field.placeholder}
                disabled={disabled}
                required={field.required}
                onChange={e => onChange(e.target.value)}
                invalid={highlightInvalid}
                aria-describedby={`${inputId}-desc ${inputId}-error`}
                aria-invalid={highlightInvalid}
            />
            <datalist id={listId}>
                {values.map(v => (
                    <option key={v} value={v} />
                ))}
            </datalist>
            {current && answer.failed && (
                <p className="mt-1 text-xs text-fg-subtle">
                    Plex values unavailable: type the value.
                </p>
            )}
        </FieldRow>
    );
};

export default PlexRuleValueField;
