import { render, screen } from '@testing-library/react';
import { ScanWarnings } from './ScanWarnings.jsx';

const LINES = [
    'Unmatched check skipped for plex/Movies: Plex could not be refreshed.',
    'File check skipped for 2 item(s) in radarr: their file records could not be loaded.',
];

describe('ScanWarnings', () => {
    it.each([
        ['no list', undefined],
        ['an empty list', []],
    ])('shows nothing for %s', (_, warnings) => {
        render(<ScanWarnings warnings={warnings} />);

        expect(screen.getByRole('status')).toBeEmptyDOMElement();
    });

    it('announces lines that arrive after it is shown, in the region already there', () => {
        const { rerender } = render(<ScanWarnings warnings={[]} />);
        const region = screen.getByRole('status');
        rerender(<ScanWarnings warnings={LINES} />);

        expect(screen.getByRole('status')).toBe(region);
        for (const line of LINES) expect(region).toContainElement(screen.getByText(line));
    });

    it('announces every line in one status box', () => {
        render(<ScanWarnings warnings={LINES} />);

        const [box, ...others] = screen.getAllByRole('status');
        expect(others).toHaveLength(0);
        for (const line of LINES) expect(box).toContainElement(screen.getByText(line));
    });

    it('hides the warning glyph from screen readers', () => {
        render(<ScanWarnings warnings={LINES} />);

        const glyphs = screen.getAllByText('warning');
        expect(glyphs).toHaveLength(LINES.length);
        for (const glyph of glyphs) expect(glyph).toHaveAttribute('aria-hidden', 'true');
    });
});
