import { useApiMutation } from '../../hooks/useApiData.js';
import { useToast } from '../../contexts/ToastContext.jsx';
import { isStalePlexCard } from '../../utils/api/nestarr.js';

const toneOf = answer => {
    if (answer.stale) return 'info';
    return answer.data?.resolved === false ? 'warning' : 'success';
};

/** One Plex write for a card: toasts Plex's answer, and calls `onGone` once the card no longer describes Plex (matched, completed or gone). */
export const usePlexWrite = (write, onGone) => {
    const toast = useToast();
    return useApiMutation(
        () =>
            write().catch(err => {
                if (!isStalePlexCard(err)) throw err;
                return { stale: true, message: err.message };
            }),
        {
            showSuccessToast: false,
            onSuccess: answer => {
                const tone = toneOf(answer);
                toast[tone](answer.message);
                if (tone !== 'warning') onGone();
            },
        }
    );
};
