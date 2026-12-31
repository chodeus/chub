/**
 * AI capability gating for the CL2K maker.
 *
 * `aiUnavailableReason` mirrors the backend's text_removal.unavailable_reason()
 * case for case; if the two drift, the UI offers buttons the server rejects.
 * Detection is narrower still — /detect-text takes the LaMa sidecar only — so it
 * needs its own gate rather than riding on the erase one.
 *
 * `readFileAsDataURL` is the page's one FileReader wrapper: every upload/import
 * awaits it, so a read that neither resolves nor rejects hangs that flow's spinner.
 */
import { useState } from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { aiUnavailableReason, lamaDetectReady, readFileAsDataURL } from './cl2kHelpers.js';
import { IdEditor, TitlePicker } from './Cl2kTitlePicker.jsx';
import { cl2kMakerAPI } from '../../utils/api/cl2k_maker.js';

const LAMA = { ai_provider: 'lama_sidecar', ai_endpoint: 'http://lama-sidecar:8418' };
const OPENAI = { ai_provider: 'openai', api_key: 'sk-proj-xxx' };

describe('aiUnavailableReason', () => {
    it('clears a fully configured provider', () => {
        expect(aiUnavailableReason(LAMA)).toBeNull();
        expect(aiUnavailableReason(OPENAI)).toBeNull();
    });

    it('blocks a provider that is missing the field it needs', () => {
        expect(aiUnavailableReason({ ai_provider: 'lama_sidecar' })).toMatch(/Endpoint/);
        expect(aiUnavailableReason({ ai_provider: 'openai' })).toMatch(/API key/);
    });

    it('blocks none, an absent config, and a dropped provider', () => {
        expect(aiUnavailableReason({ ai_provider: 'none' })).toMatch(/none/);
        expect(aiUnavailableReason(undefined)).toMatch(/none/);
        // 'huggingface' was removed upstream; the backend rejects it, so must we.
        expect(aiUnavailableReason({ ai_provider: 'huggingface' })).toMatch(/Unknown/);
    });
});

describe('lamaDetectReady', () => {
    it('is true only for a configured sidecar', () => {
        expect(lamaDetectReady(LAMA)).toBe(true);
    });

    it('is false for OpenAI, which has no detect endpoint', () => {
        expect(lamaDetectReady(OPENAI)).toBe(false);
    });

    it('is false for a sidecar with no endpoint, none, and unknown providers', () => {
        expect(lamaDetectReady({ ai_provider: 'lama_sidecar' })).toBe(false);
        expect(lamaDetectReady({ ai_provider: 'none' })).toBe(false);
        expect(lamaDetectReady({ ai_provider: 'huggingface' })).toBe(false);
        expect(lamaDetectReady(undefined)).toBe(false);
    });
});

describe('readFileAsDataURL', () => {
    it('resolves the data URL for a readable blob', async () => {
        const blob = new Blob(['hello'], { type: 'text/plain' });
        await expect(readFileAsDataURL(blob)).resolves.toMatch(/^data:text\/plain;base64,/);
    });

    it('rejects instead of hanging when the read fails', async () => {
        // jsdom's FileReader reads any Blob, so drive the failure through the
        // error event the wrapper exists to catch.
        const reader = { readAsDataURL: null, error: new Error('boom') };
        const RealFileReader = globalThis.FileReader;
        globalThis.FileReader = function () {
            reader.readAsDataURL = () => queueMicrotask(() => reader.onerror());
            return reader;
        };
        try {
            await expect(readFileAsDataURL(new Blob(['x']))).rejects.toThrow('boom');
        } finally {
            globalThis.FileReader = RealFileReader;
        }
    });

    it('rejects on an aborted read', async () => {
        const reader = { readAsDataURL: null, error: null };
        const RealFileReader = globalThis.FileReader;
        globalThis.FileReader = function () {
            reader.readAsDataURL = () => queueMicrotask(() => reader.onabort());
            return reader;
        };
        try {
            await expect(readFileAsDataURL(new Blob(['x']))).rejects.toThrow(/cancelled/);
        } finally {
            globalThis.FileReader = RealFileReader;
        }
    });
});

describe('IdEditor', () => {
    const Editor = () => {
        const [item, setItem] = useState({ title: 'The Matrix', tmdb_id: 603, imdb_id: null });
        return <IdEditor item={item} onItemChange={part => setItem(i => ({ ...i, ...part }))} />;
    };
    const type = value => fireEvent.change(screen.getByLabelText('IMDB'), { target: { value } });

    it('turns a pasted IMDb link into its id', () => {
        render(<Editor />);
        type('https://www.imdb.com/title/tt0133093/?ref_=nv');
        expect(screen.getByLabelText('IMDB')).toHaveValue('tt0133093');
        expect(screen.queryByText(/Not an IMDb id/)).toBeNull();
    });

    it('says that text without an id stays out of the filename, until it is one', () => {
        render(<Editor />);
        type('0133093');
        expect(screen.getByText(/Not an IMDb id/)).toBeInTheDocument();
        type('tt0133093');
        expect(screen.queryByText(/Not an IMDb id/)).toBeNull();
        type('');
        expect(screen.queryByText(/Not an IMDb id/)).toBeNull();
    });
});

describe('TitlePicker, a pasted TheTVDB address', () => {
    const paste = value => {
        const onPick = vi.fn();
        const toast = { error: vi.fn(), info: vi.fn() };
        render(<TitlePicker onPick={onPick} toast={toast} />);
        fireEvent.change(screen.getByPlaceholderText(/tvdb:413715/), { target: { value } });
        fireEvent.click(screen.getByRole('button', { name: 'Use ID' }));
        return { onPick, toast };
    };

    beforeEach(() => {
        vi.spyOn(cl2kMakerAPI, 'resolve').mockResolvedValue({ data: { tmdb_id: 4607 } });
        vi.spyOn(cl2kMakerAPI, 'externalIds').mockResolvedValue({ data: {} });
    });
    afterEach(() => vi.restoreAllMocks());

    it.each([
        'https://thetvdb.com/?tab=series&id=73739',
        'www.TheTVDB.com/series/73739',
        'thetvdb.com/movies/73739',
    ])('opens the title of %s', async value => {
        const { onPick } = paste(value);
        await waitFor(() =>
            expect(onPick).toHaveBeenCalledWith(
                expect.objectContaining({ tvdb_id: 73739, tmdb_id: 4607 })
            )
        );
        expect(cl2kMakerAPI.resolve).toHaveBeenCalledWith('73739', 'tvdb_id', 'movie');
    });

    it('asks for the number when the address holds only a name', () => {
        const { onPick, toast } = paste('https://thetvdb.com/series/lost');
        expect(toast.error).toHaveBeenCalledWith(expect.stringContaining('Series ID'));
        expect(onPick).not.toHaveBeenCalled();
    });

    it.each(['https://notthetvdb.com/series/73739', 'https://thetvdb.com.example/series/73739'])(
        'does not take the look-alike %s for TheTVDB',
        value => {
            const { onPick, toast } = paste(value);
            expect(toast.error).toHaveBeenCalledWith('Could not parse an ID or URL');
            expect(onPick).not.toHaveBeenCalled();
        }
    );
});
