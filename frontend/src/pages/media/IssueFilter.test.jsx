/** The filter above the issue tables of the Nestarr section, through the real nestarrAPI: only fetch is faked. */
import { screen, fireEvent, within, act } from '@testing-library/react';
import {
    fakeFetch,
    json,
    reply,
    mount,
    tableOf,
    namesIn,
    tables,
    PLEX_VIDEO,
    PLEX_ARTIST,
    artist,
    FILM,
    VA,
    REFRESH,
} from '../../test/nestarrKit.jsx';

fakeFetch();

const INCOMPLETE = 'Match Incomplete in Plex';
const NO_MATCH = 'No issue matches the filter.';
const box = () => screen.getByRole('textbox', { name: 'Filter issues by name' });
const type = text => fireEvent.change(box(), { target: { value: text } });
const chip = label => screen.getByRole('radio', { name: new RegExp(`^${label}`) });
/** Each chip's label and count, left to right. */
const chips = () =>
    screen
        .getAllByRole('radio')
        .map(each => `${each.firstChild.textContent} (${each.lastChild.textContent})`);
const picked = () => screen.getByRole('radio', { checked: true }).firstChild.textContent;
const resolved = name =>
    json(200, {
        success: true,
        message: `Plex now holds '${name}' under a Plex id`,
        data: { plex_id: '1', resolved: true },
    });

describe('The issue filter through the real API client', () => {
    it('shows a chip per table with its count, and All with the total, picked', async () => {
        await mount([FILM, VA, artist(1), artist(2)]);

        expect(chips()).toEqual([
            'All (4)',
            `${PLEX_VIDEO} (1)`,
            `${INCOMPLETE} (1)`,
            `${PLEX_ARTIST} (2)`,
        ]);
        expect(picked()).toBe('All');
    });

    it('shows the name box and no chip while the list has one table', async () => {
        await mount([artist(1), artist(2)]);

        expect(box()).toHaveValue('');
        expect(screen.queryByRole('radio')).not.toBeInTheDocument();
    });

    it('shows the table of the chip picked alone, and every table again on All', async () => {
        await mount([FILM, VA, artist(1)]);

        fireEvent.click(chip(INCOMPLETE));
        expect(tables()).toEqual([`${INCOMPLETE} (1)`]);
        expect(screen.getByText('Masters of the Universe')).not.toBeVisible();
        expect(picked()).toBe(INCOMPLETE);

        fireEvent.click(chip('All'));
        expect(tables()).toEqual([`${PLEX_VIDEO} (1)`, `${INCOMPLETE} (1)`, `${PLEX_ARTIST} (1)`]);
    });

    it('keeps the rows whose name holds the text typed, in any case and in the sort set, and counts them', async () => {
        await mount([
            FILM,
            artist(2),
            artist(10),
            artist(1),
            { ...artist(5), name: 'Someone Else' },
        ]);
        fireEvent.click(within(tableOf(PLEX_ARTIST)).getByRole('button', { name: 'Sort by Name' }));

        type('  ARTIST 1 ');
        expect(tables()).toEqual([`${PLEX_ARTIST} (2 of 4)`]);
        expect(namesIn(PLEX_ARTIST)).toEqual(['Artist 1', 'Artist 10']);
        const hiddenRow = screen.getByText('Someone Else').closest('tr');
        expect(hiddenRow).not.toBeVisible();
        // No preflight here: a display class beats `hidden`, and `last:border-0` goes to the last row in the DOM
        expect(hiddenRow).not.toHaveAttribute('class');
        expect(hiddenRow.parentElement.lastElementChild).toBeVisible();
        expect(chips()).toEqual(['All (2)', `${PLEX_VIDEO} (0)`, `${PLEX_ARTIST} (2)`]);

        type('');
        expect(tables()).toEqual([`${PLEX_VIDEO} (1)`, `${PLEX_ARTIST} (4)`]);
        expect(namesIn(PLEX_ARTIST)).toEqual(['Artist 1', 'Artist 2', 'Artist 10', 'Someone Else']);
    });

    it('opens a long table that has no button while the name box leaves it few rows', async () => {
        await mount(Array.from({ length: 12 }, (_, i) => artist(i + 1)));
        const header = () => screen.getByRole('button', { name: new RegExp(`^${PLEX_ARTIST}`) });
        expect(header()).toHaveAttribute('aria-expanded', 'false');

        type('artist 12');
        expect(header()).toHaveAttribute('aria-expanded', 'true');
        expect(namesIn(PLEX_ARTIST)).toEqual(['Artist 12']);

        type('');
        expect(header()).toHaveAttribute('aria-expanded', 'false');
    });

    it('says that nothing matches, and Clear filter shows every table again', async () => {
        await mount([FILM, artist(1)]);
        expect(screen.queryByText(NO_MATCH)).not.toBeInTheDocument();

        fireEvent.click(chip(PLEX_ARTIST));
        type('masters');
        expect(screen.getByText(NO_MATCH)).toBeVisible();
        expect(screen.queryByRole('heading', { level: 3 })).not.toBeInTheDocument();
        expect(chips()).toEqual(['All (1)', `${PLEX_VIDEO} (1)`, `${PLEX_ARTIST} (0)`]);

        fireEvent.click(screen.getByRole('button', { name: 'Clear filter' }));
        expect(tables()).toEqual([`${PLEX_VIDEO} (1)`, `${PLEX_ARTIST} (1)`]);
        expect(box()).toHaveValue('');
        expect(picked()).toBe('All');
        expect(screen.queryByText(NO_MATCH)).not.toBeInTheDocument();
    });

    it.each([
        ['the name box hides', () => type('abe')],
        ['another chip hides', () => fireEvent.click(chip(PLEX_ARTIST))],
    ])('takes the answer to a Refresh for a row %s meanwhile', async (_, hide) => {
        const answerRefresh = reply(REFRESH);
        await mount([
            { ...VA, id: 'plex_incomplete_plex_main_1', plex_id: '1', name: 'Zed' },
            { ...VA, id: 'plex_incomplete_plex_main_8', plex_id: '8', name: 'Abe' },
            artist(1),
        ]);
        fireEvent.click(within(tableOf(INCOMPLETE)).getAllByRole('button', { name: 'Refresh' })[0]);
        await screen.findByText('Refreshing...');

        hide();
        expect(screen.getByText('Zed')).not.toBeVisible();
        await act(async () => {
            answerRefresh(resolved('Zed'));
        });

        await screen.findByText("Plex now holds 'Zed' under a Plex id");
        type('');
        fireEvent.click(chip('All'));
        expect(namesIn(INCOMPLETE)).toEqual(['Abe']);
    });

    it('shows every table again when the last row of the table picked leaves the list', async () => {
        reply(REFRESH, resolved('VA'));
        await mount([VA, FILM, artist(1)]);
        fireEvent.click(chip(INCOMPLETE));
        expect(tables()).toEqual([`${INCOMPLETE} (1)`]);

        fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
        await screen.findByText("Plex now holds 'VA' under a Plex id");

        expect(tables()).toEqual([`${PLEX_VIDEO} (1)`, `${PLEX_ARTIST} (1)`]);
        expect(picked()).toBe('All');
    });

    it('keeps All picked when a later scan lists the table that left again', async () => {
        reply(REFRESH, resolved('VA'));
        reply(
            'POST /api/nestarr/scan',
            json(200, { success: true, data: { issues: [VA, FILM, artist(1)], warnings: [] } })
        );
        await mount([VA, FILM, artist(1)]);
        fireEvent.click(chip(INCOMPLETE));
        fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
        await screen.findByText("Plex now holds 'VA' under a Plex id");

        fireEvent.click(screen.getByRole('button', { name: /scan/i }));
        await screen.findByText('Nested media scan complete');

        expect(picked()).toBe('All');
        expect(tables()).toEqual([`${PLEX_VIDEO} (1)`, `${INCOMPLETE} (1)`, `${PLEX_ARTIST} (1)`]);
    });

    it('lists an issue that has no name, and the name box hides it', async () => {
        await mount([{ ...FILM, id: 'plex_unmatched_plex_main_9', name: null }, FILM]);
        expect(tables()).toEqual([`${PLEX_VIDEO} (2)`]);

        type(FILM.name.slice(0, 3));

        expect(tables()).toEqual([`${PLEX_VIDEO} (1 of 2)`]);
        expect(namesIn(PLEX_VIDEO)).toEqual([FILM.name]);
    });
});
