import { useState, useMemo, useCallback, useEffect, useRef } from 'react';
import { PageHeader } from '../../components/ui/PageHeader';
import { StatGrid } from '../../components/statistics';
import { StatCard } from '../../components/ui';
import { InstanceCard } from '../../components/instances/InstanceCard';
import { InstanceDeleteModal } from '../../components/instances/InstanceDeleteModal';
import { InstanceFormModal } from '../../components/instances/InstanceFormModal';
import { Button } from '../../components/ui/button/Button';
import { ServiceIcon } from '../../components/ui/ServiceIcon';
import { useApiData } from '../../hooks/useApiData';
import { useBusyKeys } from '../../hooks/useBusyKeys';
import { useToast } from '../../contexts/ToastContext';
import { instancesAPI } from '../../utils/api/instances';
import { configAPI } from '../../utils/api/config';
import { humanize } from '../../utils/tools';
import Spinner from '../../components/ui/Spinner.jsx';

// Friendly presets for the background media-cache reconciliation cadence
// (config.instances.sync_schedule). Cron form so the scheduler's per-name
// next-run guard prevents double-firing.
const SYNC_PRESETS = [
    { key: 'off', label: 'Off', value: '' },
    { key: '6h', label: 'Every 6 hours', value: 'cron(0 */6 * * *)' },
    { key: 'daily', label: 'Daily', value: 'cron(0 4 * * *)' },
    { key: 'weekly', label: 'Weekly', value: 'cron(0 4 * * 0)' },
];

/**
 * Instances Management page
 */
export const InstancesPage = () => {
    // Data loading
    const {
        data: instances,
        isLoading,
        error,
        execute: refreshInstances,
    } = useApiData({
        apiFunction: instancesAPI.fetchInstances,
    });

    // Toast notifications
    const toast = useToast();

    // Connection testing state
    const { isBusy: isTesting, start: startTest, stop: stopTest } = useBusyKeys();
    const [connectionStatus, setConnectionStatus] = useState({});

    // Syncing state
    const { isBusy: isSyncing, start: startSync, stop: stopSync } = useBusyKeys();

    // Auto-sync cadence (config.instances.sync_schedule). A small, secondary
    // control — the cron strings are mapped to a few friendly presets.
    const [syncSchedule, setSyncSchedule] = useState('');
    const [syncScheduleLoaded, setSyncScheduleLoaded] = useState(false);
    const [syncScheduleSaving, setSyncScheduleSaving] = useState(false);

    useEffect(() => {
        let cancelled = false;
        configAPI
            .fetchSection('instances')
            .then(resp => {
                // A sectioned GET nests under the section name
                // (data.instances.*); tolerate a flat shape too.
                const inst = resp?.data?.instances ?? resp?.data ?? {};
                if (!cancelled) setSyncSchedule(inst.sync_schedule ?? '');
            })
            .catch(() => {})
            .finally(() => {
                if (!cancelled) setSyncScheduleLoaded(true);
            });
        return () => {
            cancelled = true;
        };
    }, []);

    const handleSyncPresetChange = useCallback(
        async value => {
            const prev = syncSchedule;
            setSyncSchedule(value);
            setSyncScheduleSaving(true);
            try {
                // Send only this field; the backend merge preserves the instance
                // entries (and their redacted keys) under `instances`.
                await configAPI.updateConfig({ instances: { sync_schedule: value } });
                toast.success('Auto-sync schedule updated');
            } catch (err) {
                setSyncSchedule(prev);
                toast.error(`Couldn't update auto-sync: ${err.message}`);
            } finally {
                setSyncScheduleSaving(false);
            }
        },
        [syncSchedule, toast]
    );

    // Health, stats, logs, and libraries state
    const [healthData, setHealthData] = useState({});
    const [statsData, setStatsData] = useState({});
    const [logsData, setLogsData] = useState({});
    const [librariesData, setLibrariesData] = useState({});

    /** Load one instance's stats into statsData (best-effort, no toasts). */
    const loadStats = useCallback((serviceType, instanceName) => {
        instancesAPI
            .fetchStatistics(instanceName, { service_type: serviceType })
            .then(res => {
                if (res?.data) {
                    setStatsData(prev => ({
                        ...prev,
                        [`${serviceType}:${instanceName}`]: res.data,
                    }));
                }
            })
            .catch(() => {});
    }, []);

    const refreshHealth = useCallback(async (serviceType, instanceName) => {
        const res = await instancesAPI
            .fetchHealthStatus(instanceName, serviceType)
            .catch(() => null);
        setHealthData(prev => ({ ...prev, [`${serviceType}:${instanceName}`]: res?.data }));
    }, []);

    const handleFetchLogs = useCallback((service, instanceName) => {
        const key = `${service}:${instanceName}`;
        instancesAPI
            .fetchInstanceLogs(instanceName, { limit: 50 })
            .then(res => {
                setLogsData(prev => ({
                    ...prev,
                    [key]: res?.data?.logs || [],
                }));
            })
            .catch(() => {});
    }, []);

    const handleFetchLibraries = useCallback((service, instanceName) => {
        const key = `${service}:${instanceName}`;
        instancesAPI
            .fetchPlexLibraries(instanceName)
            .then(res => {
                const libs = res?.data?.libraries || res?.data || [];
                setLibrariesData(prev => ({ ...prev, [key]: libs }));
            })
            .catch(() => {});
    }, []);

    const { isBusy: isSavingLibraries, start: startSave, stop: stopSave } = useBusyKeys();

    const handleSaveLibraries = useCallback(
        async (service, instanceName, enabledTitles) => {
            const key = `${service}:${instanceName}`;
            startSave(key);
            try {
                await instancesAPI.updateInstanceLibraries(instanceName, enabledTitles);
                // Reflect the new enabled flags locally without a round-trip.
                setLibrariesData(prev => ({
                    ...prev,
                    [key]: (prev[key] || []).map(lib => {
                        const title = typeof lib === 'string' ? lib : lib.title;
                        return {
                            ...(typeof lib === 'string' ? { title } : lib),
                            enabled: enabledTitles.includes(title),
                        };
                    }),
                }));
                toast.success(
                    `${instanceName}: ${enabledTitles.length} librar${
                        enabledTitles.length === 1 ? 'y' : 'ies'
                    } enabled`
                );
            } catch {
                toast.error(`Failed to save libraries for ${instanceName}`);
            } finally {
                stopSave(key);
            }
        },
        [toast, startSave, stopSave]
    );

    const handleToggleInstance = useCallback(
        async (instanceName, enabled) => {
            try {
                await instancesAPI.toggleInstance(instanceName, enabled);
                toast.success(`${instanceName} ${enabled ? 'enabled' : 'disabled'}`);
                refreshInstances();
            } catch {
                toast.error(`Failed to toggle ${instanceName}`);
            }
        },
        [toast, refreshInstances]
    );

    const handleRefreshInstance = useCallback(
        async instanceName => {
            try {
                await instancesAPI.refreshInstance(instanceName);
                toast.success(`${instanceName} data refreshed`);
            } catch {
                toast.error(`Failed to refresh ${instanceName}`);
            }
        },
        [toast]
    );

    // Track if bulk testing has been performed for this page load
    const bulkTestingCompletedRef = useRef(false);

    // The open dialog, or null: {kind: 'form', serviceType, saved} or {kind: 'delete', serviceType, name, url}
    const [dialog, setDialog] = useState(null);
    // A save that ends after its dialog was closed must not close the next one.
    const closeDialog = () => setDialog(open => (open === dialog ? null : open));

    // Calculate statistics
    const statistics = useMemo(() => {
        if (!instances) return [];

        // Composite service:name keys so a name shared across services (e.g. a
        // radarr and a sonarr both called "main") doesn't collide in the status maps.
        const allInstanceKeys = [
            ...Object.keys(instances?.radarr || {}).map(n => `radarr:${n}`),
            ...Object.keys(instances?.sonarr || {}).map(n => `sonarr:${n}`),
            ...Object.keys(instances?.lidarr || {}).map(n => `lidarr:${n}`),
            ...Object.keys(instances?.plex || {}).map(n => `plex:${n}`),
        ];

        const connectedCount = allInstanceKeys.filter(key => connectionStatus[key]?.success).length;

        const failedCount = allInstanceKeys.filter(
            key => connectionStatus[key]?.success === false
        ).length;

        return [
            { label: 'Total Instances', value: allInstanceKeys.length, valueColor: '' },
            { label: 'Connected', value: connectedCount, valueColor: 'success' },
            { label: 'Failed', value: failedCount, valueColor: failedCount > 0 ? 'error' : '' },
        ];
    }, [instances, connectionStatus]);

    // Load supported instance types from backend (with hardcoded fallback)
    const { data: supportedTypesData } = useApiData({
        apiFunction: instancesAPI.fetchSupportedTypes,
        options: { showErrorToast: false },
    });

    const services = useMemo(() => {
        const types = supportedTypesData?.data?.types || supportedTypesData?.data;
        if (Array.isArray(types) && types.length > 0) {
            return types.map(t =>
                typeof t === 'string'
                    ? { type: t, label: humanize(t) }
                    : { type: t.type || t.name, label: t.label || humanize(t.type || t.name) }
            );
        }
        // Fallback if endpoint returns unexpected shape
        return [
            { type: 'radarr', label: 'Radarr' },
            { type: 'sonarr', label: 'Sonarr' },
            { type: 'lidarr', label: 'Lidarr' },
            { type: 'plex', label: 'Plex' },
        ];
    }, [supportedTypesData]);

    // Cache type schemas as they're requested
    const [typeSchemas, setTypeSchemas] = useState({});
    const loadTypeSchema = useCallback(
        async instanceType => {
            if (typeSchemas[instanceType]) return typeSchemas[instanceType];
            try {
                const result = await instancesAPI.fetchTypeSchema(instanceType);
                const schema = result?.data || null;
                setTypeSchemas(prev => ({ ...prev, [instanceType]: schema }));
                return schema;
            } catch {
                return null;
            }
        },
        [typeSchemas]
    );

    /**
     * Handle add instance action
     * @param {string} serviceType - Service type (radarr|sonarr|plex)
     */
    const handleAdd = useCallback(
        serviceType => {
            setDialog({ kind: 'form', serviceType, saved: null });
            // Pre-load schema for this service type
            loadTypeSchema(serviceType);
        },
        [loadTypeSchema]
    );

    /**
     * Handle edit instance action
     * @param {string} serviceType - Service type (radarr|sonarr|plex)
     * @param {string} instanceName - Instance name
     * @param {string} instanceUrl - Instance URL
     */
    const handleEdit = useCallback(
        (serviceType, instanceName, instanceUrl) => {
            const instanceConfig = instances?.[serviceType]?.[instanceName];
            setDialog({
                kind: 'form',
                serviceType,
                saved: {
                    name: instanceName,
                    url: instanceUrl,
                    api: instanceConfig?.api || '',
                    webhook_force_reupload: !!instanceConfig?.webhook_force_reupload,
                },
            });
        },
        [instances]
    );

    /**
     * Handle delete instance action
     * @param {string} serviceType - Service type (radarr|sonarr|plex)
     * @param {string} instanceName - Instance name
     * @param {string} instanceUrl - Instance URL
     */
    const handleDelete = useCallback((serviceType, instanceName, instanceUrl) => {
        setDialog({ kind: 'delete', serviceType, name: instanceName, url: instanceUrl });
    }, []);

    /** Test an instance's connection and refresh its health badge; a bulk test shows no toasts. */
    const handleTest = useCallback(
        async (serviceType, instanceName, instanceData, isBulkTest = false) => {
            // Add to testing set
            startTest(`${serviceType}:${instanceName}`);

            try {
                const result = await instancesAPI.testInstanceConfig({
                    service: serviceType,
                    name: instanceName,
                    url: instanceData.url,
                    api: instanceData.api,
                });

                // Success
                const successMessage =
                    result?.message || result?.data?.message || 'Connection successful';

                setConnectionStatus(prev => ({
                    ...prev,
                    [`${serviceType}:${instanceName}`]: {
                        success: true,
                        message: successMessage,
                        timestamp: Date.now(),
                    },
                }));

                // Only show toast for manual tests (not bulk tests)
                if (!isBulkTest) {
                    try {
                        toast.success(`${instanceName}: ${successMessage}`);
                    } catch (toastError) {
                        console.warn('Toast notification failed:', toastError);
                        // Don't rethrow - connection test was successful
                    }
                }
            } catch (error) {
                // Failure - Handle case where error might be undefined or have unexpected structure
                console.error('Connection test error for', instanceName, ':', error);

                let errorMessage = 'Connection failed';
                if (error && typeof error === 'object') {
                    errorMessage =
                        error.message || error.error || String(error) || 'Connection failed';
                } else if (error) {
                    errorMessage = String(error);
                }

                setConnectionStatus(prev => ({
                    ...prev,
                    [`${serviceType}:${instanceName}`]: {
                        success: false,
                        message: errorMessage,
                        timestamp: Date.now(),
                    },
                }));

                // Only show toast for manual tests (not bulk tests)
                if (!isBulkTest) {
                    toast.error(`${instanceName}: ${errorMessage}`);
                }
            } finally {
                await refreshHealth(serviceType, instanceName);

                // Remove from testing set
                stopTest(`${serviceType}:${instanceName}`);
            }
        },
        [toast, refreshHealth, startTest, stopTest]
    );

    /**
     * Handle sync for an instance
     * @param {string} serviceType - Service type (radarr|sonarr|plex)
     * @param {string} instanceName - Instance name
     */
    const handleSync = useCallback(
        async (serviceType, instanceName) => {
            // Add to syncing set
            startSync(`${serviceType}:${instanceName}`);

            try {
                await instancesAPI.syncInstance(instanceName);
                toast.success(`Sync initiated for ${instanceName}`);
            } catch (error) {
                console.error('Instance sync error for', instanceName, ':', error);
                const errorMessage =
                    error?.message || error?.error || String(error) || 'Sync failed';
                toast.error(`${instanceName}: ${errorMessage}`);
            } finally {
                stopSync(`${serviceType}:${instanceName}`);
            }
        },
        [toast, startSync, stopSync]
    );

    /**
     * Perform bulk testing of all instances ONCE when page loads and instances data is available
     */
    useEffect(() => {
        if (!instances || bulkTestingCompletedRef.current) return;

        // Mark bulk testing as completed to prevent repeated execution
        bulkTestingCompletedRef.current = true;

        // Collect all instances to test
        const instancesToTest = [];

        services.forEach(service => {
            const serviceInstances = instances[service.type] || {};
            Object.entries(serviceInstances).forEach(([name, data]) => {
                instancesToTest.push({
                    serviceType: service.type,
                    instanceName: name,
                    instanceData: data,
                });
            });
        });

        // Test all instances with isBulkTest=true to suppress toasts
        instancesToTest.forEach(({ serviceType, instanceName, instanceData }) => {
            handleTest(serviceType, instanceName, instanceData, true);
        });
    }, [instances, handleTest, services]);

    // After each change, for every instance: a rename or delete can let another one sync.
    useEffect(() => {
        Object.entries(instances || {}).forEach(([serviceType, named]) => {
            if (!named || typeof named !== 'object') return; // sync_schedule
            Object.keys(named).forEach(name => loadStats(serviceType, name));
        });
    }, [instances, loadStats]);

    // One key in every view: a reload must not empty a half-typed form.
    const dialogView =
        dialog &&
        (dialog.kind === 'form' ? (
            <InstanceFormModal
                key="dialog"
                serviceType={dialog.serviceType}
                saved={dialog.saved}
                onClose={closeDialog}
                onSaved={form => {
                    closeDialog();
                    // Bypass cache to show updated data
                    refreshInstances({ useCache: false });
                    handleTest(dialog.serviceType, form.name, form, true);
                }}
            />
        ) : (
            <InstanceDeleteModal
                key="dialog"
                serviceType={dialog.serviceType}
                name={dialog.name}
                url={dialog.url}
                onClose={closeDialog}
                onDeleted={() => {
                    closeDialog();
                    refreshInstances({ useCache: false });
                }}
            />
        ));

    // Loading state
    if (isLoading) {
        return (
            <div className="flex flex-col gap-5">
                <PageHeader
                    title="Instances"
                    description="Radarr, Sonarr, Lidarr, and Plex connections."
                />
                <Spinner size="large" text="Loading instances..." center />
                {dialogView}
            </div>
        );
    }

    // Error state
    if (error) {
        return (
            <div className="flex flex-col gap-5">
                <PageHeader
                    title="Instances"
                    description="Radarr, Sonarr, Lidarr, and Plex connections."
                />
                <div className="text-center py-12">
                    <p className="text-error">Error loading instances: {error.message}</p>
                    <Button variant="primary" onClick={() => refreshInstances()} className="mt-4">
                        Retry
                    </Button>
                </div>
                {dialogView}
            </div>
        );
    }

    return (
        <div className="flex flex-col gap-5">
            {/* Page Header */}
            <PageHeader
                title="Instances"
                description="Radarr, Sonarr, Lidarr and Plex connections."
            />

            {/* Statistics */}
            <StatGrid columns={3}>
                {statistics.map(stat => (
                    <StatCard
                        key={stat.label}
                        label={stat.label}
                        value={stat.value}
                        valueColor={stat.valueColor}
                    />
                ))}
            </StatGrid>

            {/* Auto-sync cadence — small, secondary control. Reconciles the
                media cache from these instances (a safety-net behind webhooks);
                full library stats live on the Statistics page. */}
            <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-dense text-fg-subtle">
                <span className="material-symbols-outlined text-[16px]" aria-hidden="true">
                    sync
                </span>
                <span>Auto-sync library from instances</span>
                <select
                    className="h-11 bg-surface border border-border rounded-md px-2 text-fg text-dense disabled:opacity-50"
                    value={(SYNC_PRESETS.find(p => p.value === syncSchedule) || {}).key ?? 'custom'}
                    disabled={!syncScheduleLoaded || syncScheduleSaving}
                    onChange={e => {
                        const preset = SYNC_PRESETS.find(p => p.key === e.target.value);
                        if (preset) handleSyncPresetChange(preset.value);
                    }}
                >
                    {SYNC_PRESETS.map(p => (
                        <option key={p.key} value={p.key}>
                            {p.label}
                        </option>
                    ))}
                    {!SYNC_PRESETS.some(p => p.value === syncSchedule) && (
                        <option value="custom">Custom ({syncSchedule})</option>
                    )}
                </select>
                {syncScheduleSaving && <span>saving…</span>}
            </div>

            {/* Service Sections */}
            {services.map(service => (
                <div key={service.type}>
                    {/* Service Header */}
                    <div className="flex flex-wrap items-center justify-between gap-3 mb-4">
                        <h2 className="font-display text-heading font-semibold text-fg flex items-center gap-2.5">
                            <ServiceIcon service={service.type} size="small" />
                            {service.label} Instances
                        </h2>
                        <Button variant="primary" onClick={() => handleAdd(service.type)}>
                            + Add {service.label}
                        </Button>
                    </div>

                    {/* Instance rows */}
                    <div className="flex flex-col gap-3">
                        {Object.entries(instances?.[service.type] || {}).map(([name, data]) => (
                            <InstanceCard
                                key={name}
                                instance={{ name, ...data }}
                                serviceType={service.type}
                                connectionStatus={connectionStatus[`${service.type}:${name}`]}
                                healthStatus={healthData[`${service.type}:${name}`]}
                                instanceStats={statsData[`${service.type}:${name}`]}
                                instanceLogs={logsData[`${service.type}:${name}`]}
                                plexLibraries={librariesData[`${service.type}:${name}`]}
                                isTesting={isTesting(`${service.type}:${name}`)}
                                isSyncing={isSyncing(`${service.type}:${name}`)}
                                onTest={() => handleTest(service.type, name, data)}
                                onSync={() => handleSync(service.type, name)}
                                onEdit={() => handleEdit(service.type, name, data.url)}
                                onDelete={() => handleDelete(service.type, name, data.url)}
                                onFetchLogs={() => handleFetchLogs(service.type, name)}
                                onFetchLibraries={() => handleFetchLibraries(service.type, name)}
                                onSaveLibraries={titles =>
                                    handleSaveLibraries(service.type, name, titles)
                                }
                                isSavingLibraries={isSavingLibraries(`${service.type}:${name}`)}
                                onToggle={handleToggleInstance}
                                onRefresh={handleRefreshInstance}
                            />
                        ))}
                    </div>

                    {/* Empty State */}
                    {Object.keys(instances?.[service.type] || {}).length === 0 && (
                        <div className="text-center py-12 text-fg-muted">
                            <p>No {service.label} instances configured</p>
                        </div>
                    )}
                </div>
            ))}

            {dialogView}
        </div>
    );
};
