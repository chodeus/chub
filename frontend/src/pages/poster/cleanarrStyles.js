// Pills mix with --surface, not transparent, so a selected row's tint can't dim their text.
export const bloatPill = {
    padding: '1px 6px',
    borderRadius: '9999px',
    background: 'color-mix(in srgb, var(--error) 20%, var(--surface))',
    color: 'var(--error)',
    fontWeight: 600,
    fontSize: '10px',
};
export const stalePill = {
    padding: '1px 6px',
    borderRadius: '9999px',
    background: 'color-mix(in srgb, var(--warning) 20%, var(--surface))',
    color: 'var(--warning)',
    fontWeight: 600,
    fontSize: '10px',
};
export const typeBadge = {
    fontSize: '9px',
    textTransform: 'uppercase',
    letterSpacing: '0.08em',
    padding: '1px 6px',
    borderRadius: '4px',
    background: 'var(--surface-alt)',
    color: 'var(--text-tertiary)',
};
