import { render, screen } from '@testing-library/react';
import { JobDetail } from './JobDetail.jsx';

const phase = (started_at, rest) => ({ name: 'sync', started_at, ...rest });

it('shows a phase that ran twice in one job as two rows, each with its own time', () => {
    const errors = vi.spyOn(console, 'error').mockImplementation(() => {});
    const phases = [
        phase('2026-12-26T10:00:00Z', { status: 'success', duration_s: 5 }),
        phase('2026-12-26T10:01:00Z', { status: 'running' }),
    ];

    render(<JobDetail detail={{ phases }} now={Date.parse('2026-12-26T10:02:30Z')} />);

    expect(screen.getAllByText('sync')).toHaveLength(2);
    expect(screen.getByText('5s')).toBeInTheDocument();
    expect(screen.getByText('1m 30s')).toBeInTheDocument();
    // React logs an error when two rows share a key.
    expect(errors).not.toHaveBeenCalled();
    errors.mockRestore();
});
