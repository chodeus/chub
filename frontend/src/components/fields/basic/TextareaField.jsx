/**
 * TextareaField Component
 *
 * Multi-line text input field using primitive composition.
 */

import React, { useCallback } from 'react';
import {
    FieldWrapper,
    FieldLabel,
    FieldError,
    FieldDescription,
    TextareaBase,
} from '../primitives';

export const TextareaField = React.memo(
    ({
        field,
        value,
        onChange,
        disabled = false,
        highlightInvalid = false,
        errorMessage = null,
        onBlur,
    }) => {
        const handleChange = useCallback(
            e => {
                onChange(e.target.value);
            },
            [onChange]
        );

        const inputId = field.id || `field-${field.key}`;

        return (
            <FieldWrapper invalid={highlightInvalid}>
                <FieldLabel
                    htmlFor={inputId}
                    label={field.label}
                    required={field.required}
                    helpText={field.helpText}
                />
                <TextareaBase
                    id={inputId}
                    name={field.key}
                    // A list setting is edited as one entry per line.
                    value={Array.isArray(value) ? value.join('\n') : (value ?? '')}
                    placeholder={field.placeholder}
                    disabled={disabled}
                    required={field.required}
                    maxLength={field.maxLength}
                    minLength={field.minLength}
                    rows={field.rows || 4}
                    onChange={handleChange}
                    onBlur={onBlur}
                    invalid={highlightInvalid}
                    aria-describedby={`${field.descId || `${inputId}-desc`} ${field.errorId || `${inputId}-error`}`.trim()}
                    aria-invalid={highlightInvalid}
                />
                <FieldDescription
                    id={field.descId || `${inputId}-desc`}
                    description={field.description}
                />
                <FieldError id={field.errorId || `${inputId}-error`} message={errorMessage} />
            </FieldWrapper>
        );
    }
);

TextareaField.displayName = 'TextareaField';
