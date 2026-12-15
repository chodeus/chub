/** A Plex border rule's value: free text, suggesting what Plex has for the row's match. */
import React, { useCallback } from 'react';
import { FieldRow, InputBase } from '../primitives';
import { useApiData } from '../../../hooks/useApiData.js';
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
    const fetchValues = useCallback(
        async () => ({ match, response: await borderReplacerrAPI.fetchRuleValues(match) }),
        [match]
    );
    const { data, error } = useApiData({
        apiFunction: fetchValues,
        options: { showErrorToast: false },
        dependencies: [match],
    });
    // A previous match's list stays in data while the next loads, and after it fails.
    const values = data?.match === match ? data.response?.data?.values || [] : [];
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
            {error && (
                <p className="mt-1 text-xs text-fg-subtle">
                    Plex values unavailable: type the value.
                </p>
            )}
        </FieldRow>
    );
};

export default PlexRuleValueField;
