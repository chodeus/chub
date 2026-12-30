import React, { useEffect, useState } from 'react';

import Spinner from '../../components/ui/Spinner.jsx';
import { postersAPI } from '../../utils/api/posters.js';
import PickerThumb from './PickerThumb.jsx';

const listed = new Intl.ListFormat('en', { type: 'conjunction' });

/** The part of the poster picker with the pictures online sources have of an artist or album. */
const OnlinePictures = ({ mediaId, square, busy, onPick }) => {
    const [found, setFound] = useState(null);

    useEffect(() => {
        const controller = new AbortController();
        const { signal } = controller;
        postersAPI
            .fetchOnlinePictures(mediaId, signal)
            .then(res => signal.aborted || setFound(res.data))
            .catch(e => signal.aborted || setFound({ error: e?.message || 'the request failed' }));
        return () => controller.abort();
    }, [mediaId]);

    return (
        <section className="mt-5">
            <h3 className="text-sm font-semibold text-fg mb-1">Online pictures</h3>
            <p className="text-xs text-fg-subtle mb-3">
                An online picture goes straight to Plex with either Apply Method, and is saved &amp;
                locked.
            </p>
            {!found ? (
                <Spinner size="small" text="Asking the online sources…" />
            ) : found.error ? (
                <p className="text-sm text-error">
                    Couldn&apos;t load online pictures: {found.error}
                </p>
            ) : (
                <>
                    {found.pictures.length > 0 && (
                        <div className="grid grid-cols-3 sm:grid-cols-4 md:grid-cols-6 gap-3">
                            {found.pictures.map(picture => (
                                <PickerThumb
                                    key={picture.url}
                                    src={picture.url}
                                    alt={`From ${picture.name}`}
                                    label={picture.name}
                                    busy={busy}
                                    square={square}
                                    onPick={() => onPick(picture)}
                                />
                            ))}
                        </div>
                    )}
                    <div className="mt-2 text-sm text-fg-muted">
                        {!found.pictures.length && !found.silent.length && (
                            <p>No online source that CHUB can ask has a picture.</p>
                        )}
                        {found.silent.length > 0 && (
                            <p>No answer from {listed.format(found.silent)}. Try again later.</p>
                        )}
                        {found.without_key.length > 0 && (
                            <p>
                                For pictures from {listed.format(found.without_key)}, enter a
                                working key under Settings → General.
                            </p>
                        )}
                    </div>
                </>
            )}
        </section>
    );
};

export default OnlinePictures;
