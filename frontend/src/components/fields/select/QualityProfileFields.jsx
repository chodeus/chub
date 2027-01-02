/** Quality profiles, picked from those the module's chosen instances have: one, or a list. */
import React, { useMemo } from 'react';
import { DropdownField } from './DropdownField.jsx';
import { MultiSelectField } from './MultiSelectField.jsx';
import { useApiData } from '../../../hooks/useApiData.js';
import { instancesAPI } from '../../../utils/api';

const exact = name => name;
const anyCase = name => name.trim().toLowerCase();

/** The chosen instances' profiles by name, and what to tell the user when some are missing. */
const useQualityProfiles = (field, instances, keyOf) => {
    const { profile_types: types, none_picked_is_all: orAll } = field;
    const { data, isLoading, error } = useApiData({
        apiFunction: instancesAPI.fetchQualityProfiles,
        options: { showErrorToast: false },
    });
    return useMemo(() => {
        const all = orAll && !instances?.length;
        const picked = types
            .flatMap(type => Object.entries(data?.data?.profiles?.[type] || {}))
            .filter(([name]) => all || instances?.includes(name));
        const readable = picked.filter(([, profiles]) => profiles);
        const unread = picked.filter(([, profiles]) => !profiles).map(([name]) => name);
        const found = new Map();
        for (const [instance, profiles] of readable) {
            for (const { name, upgrades_allowed: upgrades } of profiles) {
                const profile = found.get(keyOf(name)) || {
                    name,
                    upgrades: false,
                    locked: false,
                    has: [],
                };
                profile.upgrades ||= upgrades;
                profile.locked ||= !upgrades;
                profile.has.push(instance);
                found.set(keyOf(name), profile);
            }
        }
        let problem = null;
        if (error) problem = "CHUB couldn't read the quality profiles.";
        else if (unread.length)
            problem = `CHUB couldn't read the profiles of ${unread.join(', ')}. Check that ${unread.length > 1 ? 'they are' : 'it is'} enabled and running.`;
        let placeholder = null;
        if (isLoading) placeholder = 'Loading…';
        else if (!error && !picked.length) placeholder = 'Pick an instance first';
        else if (!found.size) placeholder = 'No profiles to pick from';
        return {
            profiles: [...found.values()].sort((a, b) => a.name.localeCompare(b.name)),
            readable: readable.map(([instance]) => instance),
            ready: !isLoading && picked.length > 0,
            problem,
            placeholder,
        };
    }, [data, isLoading, error, instances, types, orAll, keyOf]);
};

const labelOf = (name, notes) => {
    const said = notes.filter(Boolean);
    return said.length ? `${name} (${said.join('; ')})` : name;
};

export const QualityProfileField = ({ field, value, instances, errorMessage, ...props }) => {
    const { profiles, readable, ready, problem, placeholder } = useQualityProfiles(
        field,
        instances,
        anyCase
    );
    const options = useMemo(() => {
        const saved = value && profiles.find(({ name }) => anyCase(name) === anyCase(value));
        // A saved name no instance has stays listed, so the page shows what a run will look for.
        const listed =
            value && !saved ? [...profiles, { name: value, upgrades: false, has: [] }] : profiles;
        return listed.map(profile => {
            const lacking = readable.filter(instance => !profile.has.includes(instance));
            return {
                value: profile === saved ? value : profile.name,
                label: labelOf(profile.name, [
                    field.wants_upgrades
                        ? profile.locked && 'upgrades are off'
                        : profile.upgrades && 'allows upgrades',
                    lacking.length > 0 && `not in ${lacking.join(', ')}`,
                ]),
            };
        });
    }, [profiles, readable, value, field.wants_upgrades]);

    return (
        <DropdownField
            {...props}
            field={{ ...field, options, placeholder: placeholder || 'Pick a profile…' }}
            value={value}
            errorMessage={
                errorMessage || problem || (ready && !value ? field.unpicked_message : null)
            }
        />
    );
};

export const QualityProfilesField = ({ field, value, instances, errorMessage, ...props }) => {
    const { profiles, ready, problem, placeholder } = useQualityProfiles(field, instances, exact);
    const options = useMemo(
        () => profiles.map(({ name, has }) => ({ value: name, label: labelOf(name, has) })),
        [profiles]
    );
    const gone = (Array.isArray(value) ? value : []).filter(
        name => !profiles.some(profile => profile.name === name)
    );

    return (
        <MultiSelectField
            {...props}
            field={{
                ...field,
                options,
                unordered: true,
                placeholder: 'Add a profile…',
                empty_placeholder: placeholder,
            }}
            value={value}
            errorMessage={
                errorMessage ||
                problem ||
                (ready && gone.length > 0
                    ? `No picked instance has ${gone.join(', ')}. Add its new name, or remove it.`
                    : null)
            }
        />
    );
};
