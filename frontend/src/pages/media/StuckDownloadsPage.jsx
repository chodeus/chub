import React, { useMemo } from 'react';
import { Link } from 'react-router';
import { useApiData } from '../../hooks/useApiData.js';
import { queueAPI } from '../../utils/api/queue.js';
import { LoadingButton, PageHeader, ScanWarnings, Spinner } from '../../components/ui/index.js';
import { ManageSectionHeader } from './ManageSectionHeader.jsx';

const SETTINGS_PATH = '/settings/modules/queue_cleanarr';

// In page order: what you have to act on comes first
const groups = dryRun => [
    {
        status: 'needs_you',
        title: 'Needs You',
        icon: 'front_hand',
        iconClass: 'text-warning',
        countClass: 'text-warning bg-warning/10',
        hint: 'CHUB leaves these alone. Import or remove each one in its own app.',
    },
    {
        status: 'failed',
        title: 'Could Not Check',
        icon: 'error',
        iconClass: 'text-error',
        countClass: 'text-error bg-error/10',
        hint: 'Reading these failed, so CHUB leaves them alone. Refresh to try again; the Queue Cleanarr log has the details.',
    },
    {
        status: 'would_move',
        title: 'Not Needed',
        icon: 'playlist_remove',
        iconClass: 'text-success',
        countClass: 'text-success bg-success/10',
        hint: dryRun
            ? 'Your library already has as good a file. Dry Run is on, so a Queue Cleanarr run only lists these.'
            : 'Your library already has as good a file. A Queue Cleanarr run moves these out of the queue; they stay in your download client.',
    },
    {
        status: 'waiting',
        title: 'Waiting',
        icon: 'schedule',
        iconClass: 'text-info',
        countClass: 'text-info bg-info/10',
        hint: 'Your library already has as good a file, but these were grabbed too recently to move.',
    },
];

const DownloadRow = ({ download }) => (
    <li className="px-4 py-3 border-t border-border-light first:border-0">
        <div className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5">
            <span className="font-semibold text-sm text-fg break-all min-w-0">
                {download.title}
            </span>
            <span className="text-xs text-fg-subtle">{download.instance}</span>
        </div>
        <p className="m-0 mt-1 text-sm text-fg-muted break-words">{download.reason}</p>
        {download.messages.map(message => (
            <p key={message} className="m-0 mt-0.5 text-xs text-fg-subtle break-words">
                {message}
            </p>
        ))}
    </li>
);

const DownloadGroup = ({ group, downloads }) => (
    <section>
        <ManageSectionHeader {...group} count={downloads.length} />
        <p className="m-0 mb-3 text-sm text-fg-muted">{group.hint}</p>
        <ul className="m-0 p-0 list-none bg-surface border border-border rounded-xl overflow-hidden">
            {downloads.map(download => (
                <DownloadRow key={`${download.instance} ${download.id}`} download={download} />
            ))}
        </ul>
    </section>
);

const Notice = ({ children }) => (
    <p className="m-0 p-4 rounded-lg bg-surface border border-border text-sm text-fg-muted">
        {children}
    </p>
);

const Downloads = ({ data }) => {
    if (!data.instances_selected) {
        return (
            <Notice>
                No instances picked. Choose them in the{' '}
                <Link className="text-accent hover:underline" to={SETTINGS_PATH}>
                    Queue Cleanarr settings
                </Link>
                .
            </Notice>
        );
    }
    if (data.downloads.length === 0) {
        return (
            <Notice>
                {data.read.length > 0
                    ? `No stuck downloads in ${data.read.join(', ')}.`
                    : 'No queue was read.'}
            </Notice>
        );
    }
    return groups(data.dry_run).map(group => {
        const downloads = data.downloads.filter(d => d.status === group.status);
        return downloads.length > 0 ? (
            <DownloadGroup key={group.status} group={group} downloads={downloads} />
        ) : null;
    });
};

/** The downloads the *arrs finished but won't import, read live, and what each one needs. */
const StuckDownloadsPage = () => {
    const {
        data: response,
        isLoading,
        error,
        refresh,
    } = useApiData({
        apiFunction: queueAPI.getStuck,
    });
    const data = response?.data;
    const warnings = useMemo(
        () => [
            ...(data?.unread || []).map(name => `${name}: the queue could not be read.`),
            ...(data?.unusable || []).map(
                name => `${name}: picked, but disabled or no longer configured.`
            ),
        ],
        [data]
    );

    return (
        <div className="flex flex-col gap-6">
            <PageHeader
                title="Stuck Downloads"
                description="Downloads that Radarr, Sonarr or Lidarr won't import"
                actions={
                    <LoadingButton
                        variant="surface"
                        icon="refresh"
                        loading={isLoading}
                        loadingText="Reading…"
                        onClick={() => refresh()}
                    >
                        Refresh
                    </LoadingButton>
                }
            />
            <ScanWarnings warnings={warnings} />
            {error && !isLoading && (
                <div className="p-3 rounded-lg bg-error/10 border border-error/30 text-sm text-error">
                    {data
                        ? 'The queues could not be read again, so this list may be out of date.'
                        : 'The queues could not be read.'}
                </div>
            )}
            {data && <Downloads data={data} />}
            {!data && isLoading && <Spinner size="large" text="Reading the queues…" center />}
        </div>
    );
};

export default StuckDownloadsPage;
