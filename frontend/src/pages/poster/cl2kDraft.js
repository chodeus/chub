// The page unmounts on navigation: keep the title + builder selections in
// sessionStorage (clears on tab close) so returning restores the work.
export const SS_ITEM = 'cl2k:item';
export const SS_SELKEY = 'cl2k:selKey';
export const SS_BUILDER = 'cl2k:builder';

export const ssRead = (key, fallback) => {
    try {
        const raw = sessionStorage.getItem(key);
        return raw == null ? fallback : JSON.parse(raw);
    } catch {
        return fallback;
    }
};
export const ssWrite = (key, value) => {
    try {
        sessionStorage.setItem(key, JSON.stringify(value));
    } catch {
        /* sessionStorage unavailable (private mode / quota) — skip */
    }
};
export const ssRemove = key => {
    try {
        sessionStorage.removeItem(key);
    } catch {
        /* noop */
    }
};
