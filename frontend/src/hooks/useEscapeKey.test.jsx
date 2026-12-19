/** Guards that Escape stops the moment its owner turns it off, before React's passive effects run. */
import { useState } from 'react';
import { createRoot } from 'react-dom/client';
import { useEscapeKey } from './useEscapeKey.js';

const Probe = ({ onEscape }) => {
    const [active, setActive] = useState(true);
    useEscapeKey(onEscape, active);
    // Off in a microtask, as useApiMutation raises its loading flag (and a dialog drops Escape) when a request starts.
    const start = () => Promise.resolve().then(() => setActive(false));
    return (
        <button type="button" onClick={start}>
            {active ? 'closable' : 'busy'}
        </button>
    );
};

describe('useEscapeKey', () => {
    let actEnvironment;
    beforeEach(() => {
        // React's real scheduler, as in the browser: act() would flush effects before Escape.
        actEnvironment = globalThis.IS_REACT_ACT_ENVIRONMENT;
        globalThis.IS_REACT_ACT_ENVIRONMENT = false;
    });
    afterEach(() => {
        globalThis.IS_REACT_ACT_ENVIRONMENT = actEnvironment;
    });

    it('ignores Escape as soon as the screen shows it is off', async () => {
        const container = document.createElement('div');
        document.body.appendChild(container);
        const root = createRoot(container);
        const onEscape = vi.fn();
        root.render(<Probe onEscape={onEscape} />);
        await vi.waitFor(() => expect(container.textContent).toBe('closable'));

        const pressedOnceBusy = new Promise(resolve => {
            const watch = new MutationObserver(() => {
                if (container.textContent !== 'busy') return;
                watch.disconnect();
                document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }));
                resolve();
            });
            watch.observe(container, { childList: true, subtree: true, characterData: true });
        });
        container.querySelector('button').click();
        await pressedOnceBusy;
        await new Promise(resolve => setTimeout(resolve, 20));

        expect(onEscape).not.toHaveBeenCalled();
        root.unmount();
        container.remove();
    });
});
