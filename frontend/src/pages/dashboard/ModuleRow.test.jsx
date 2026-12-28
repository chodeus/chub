import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import ModuleRow from './ModuleRow.jsx';

const NOW = new Date('2026-12-28T07:00:00');
const inHours = hours => new Date(NOW.getTime() + hours * 3_600_000);

/** The row as the Dashboard draws it, with what the user can press. */
const draw = props => {
    const on = { onToggle: vi.fn(), onRun: vi.fn(), onCancel: vi.fn() };
    const { container } = render(
        <MemoryRouter>
            <ModuleRow
                mod={{ name: 'nohl', schedule: 'daily(09:00)' }}
                subRows={[]}
                upcoming={{ next: inHours(2) }}
                now={NOW}
                isOpen={false}
                {...on}
                {...props}
            />
        </MemoryRouter>
    );
    const rows = () => [...container.children].map(row => row.textContent);
    return { ...on, rows, dot: () => container.querySelector('.rounded-full') };
};

const SUB_ROWS = [
    { kind: 'profile', label: 'HD', schedule: 'daily(10:00)' },
    {
        kind: 'profile',
        label: '4K',
        schedule: 'cron(0 9 * * *)',
        next_run: inHours(5).toISOString(),
    },
    {
        kind: 'block',
        label: 'weekly',
        schedule: 'daily(11:00)',
        overrides: { dry_run: true, days: 7 },
    },
    { kind: 'block', label: 'off', schedule: 'daily(11:00)', enabled: false },
    { kind: 'block', label: 'unknown', schedule: 'cron(0 9 * * *)' },
];

it('shows the schedule and the time to the next run, and asks to run it', () => {
    const { rows, onRun, onToggle } = draw();

    expect(rows()).toHaveLength(1);
    expect(rows()[0]).toMatch(/Nohl.*AUTO.*—.*2h.*Run$/);
    fireEvent.click(screen.getByText('Nohl').closest('.grid'));
    fireEvent.click(screen.getByRole('button', { name: 'Run' }));
    expect(onRun).toHaveBeenCalledTimes(1);
    expect(onToggle).not.toHaveBeenCalled();
});

it.each([
    ['Run', undefined],
    ['Running', { status: 'running', job_id: 7 }],
])('pins the %s button to the right edge, on the colour of its row', (name, state) => {
    draw({ state });

    const cell = screen.getByRole('button', { name }).parentElement;
    expect(cell).toHaveClass('sticky', 'right-0', 'bg-inherit');
    expect(cell.parentElement).toHaveClass('bg-surface');
});

it('shows a module without a schedule as manual, with no next run', () => {
    const { rows } = draw({ mod: { name: 'nohl' }, upcoming: undefined });

    expect(rows()[0]).toMatch(/MANUALManual——Run$/);
});

it('cancels the job of a module that runs now, whatever its last run says', () => {
    const { rows, onCancel } = draw({
        mod: { name: 'nohl', schedule: 'daily(09:00)', last_run_status: 'success' },
        state: { status: 'running', job_id: 5 },
    });

    expect(rows()[0]).toMatch(/running…Running$/);
    fireEvent.click(screen.getByRole('button', { name: 'Running' }));
    expect(onCancel).toHaveBeenCalledExactlyOnceWith(5);
});

it('shows when a job ended, and offers no cancel for it', () => {
    const last_run = inHours(-3).toISOString();
    const { rows } = draw({ state: { status: 'success', job_id: 5, last_run } });

    expect(rows()[0]).toMatch(/3h ago/);

    expect(screen.getByRole('button')).toHaveTextContent(/^Run$/);
});

it.each([
    ['success', '--success'],
    ['error', '--error'],
    ['running', '--accent'],
    ['cancelled', '--text-faint'],
    [undefined, '--text-faint'],
])('colours the dot of a last run that ended as %s', (last_run_status, token) => {
    const { dot } = draw({ mod: { name: 'nohl', last_run_status } });

    expect(dot().style.background).toBe(`var(${token})`);
});

it('asks to open when it is pressed, and stays shut until then', () => {
    const { rows, onToggle, onRun } = draw({ subRows: SUB_ROWS });
    expect(rows()).toHaveLength(1);
    fireEvent.click(screen.getByRole('button', { name: 'Run' }));
    expect(onRun).toHaveBeenCalledTimes(1);
    expect(onToggle).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText('Nohl').closest('.grid'));
    expect(onToggle).toHaveBeenCalledTimes(1);
});

it('names what each profile and block does while it is open', () => {
    const { rows } = draw({ subRows: SUB_ROWS, isOpen: true });

    const [, hd, uhd, weekly, off, unknown] = rows();
    expect(hd).toMatch(/^HDprofile.*3h/);
    expect(uhd).toMatch(/^4Kprofile.*5h/);
    expect(weekly).toMatch(/^weeklyblock.*dry_run, days.*4h/);
    expect(off).toMatch(/^offblock.*paused$/);
    expect(unknown).toMatch(/^unknownblock.*—$/);
});
