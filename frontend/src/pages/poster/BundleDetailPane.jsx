import React from 'react';
import { Button, LoadingButton } from '../../components/ui/index.js';
import { formatBytes } from '../../utils/tools.js';
import { detailCounts, isBloat } from './bundleTree.js';
import VariantTile from './VariantTile.jsx';
import { VARIANT_DELETES_OFF } from './cleanarrRequests.js';

const DetailHeader = ({ detail, selected, isMobile, selectNode, counts }) => {
    const {
        bloatInDetail,
        plexInDetail,
        activeInDetail,
        staleInDetail,
        reclaimableBytes,
        subtreeBloat,
    } = counts;
    return (
        <header className="p-4 border-b border-border">
            {isMobile && (
                <button
                    type="button"
                    onClick={() => selectNode(null)}
                    className="mb-2 min-h-11 text-sm text-fg cursor-pointer inline-flex items-center gap-1 hover:underline"
                >
                    ← Back to list
                </button>
            )}
            <div className="text-xs text-fg-muted mb-1 flex items-center gap-2">
                {detail.breadcrumb.map((crumb, i) => (
                    <React.Fragment key={crumb.key}>
                        {i > 0 && <span className="text-fg-subtle">›</span>}
                        {crumb.node ? (
                            <button
                                type="button"
                                onClick={() => selectNode(crumb.node)}
                                className="cursor-pointer hover:text-fg"
                            >
                                {crumb.label}
                            </button>
                        ) : (
                            <span>{crumb.label}</span>
                        )}
                    </React.Fragment>
                ))}
            </div>
            <h3 className="font-display text-lg font-semibold text-fg m-0">
                {detail.breadcrumb[detail.breadcrumb.length - 1].label}
            </h3>
            <div className="font-mono text-xs text-fg-muted mt-1.5">
                {detail.variants.length} variants ·{' '}
                <span className="text-success">{activeInDetail} active</span> ·{' '}
                <span className="text-error">{bloatInDetail} bloat here</span>
                {staleInDetail > 0 && (
                    <>
                        {' '}
                        ·{' '}
                        <span style={{ color: 'var(--warning)' }}>
                            {staleInDetail} stale duplicate
                            {staleInDetail === 1 ? '' : 's'}
                        </span>
                    </>
                )}
                {selected?.kind === 'show' && subtreeBloat > bloatInDetail && (
                    <>
                        {' '}
                        · <span className="text-fg-subtle">{subtreeBloat} in subtree</span>
                    </>
                )}
                {plexInDetail > 0 && (
                    <>
                        {' '}
                        · <span className="text-fg-subtle">{plexInDetail} plex</span>
                    </>
                )}
                {bloatInDetail > 0 && <> · {formatBytes(reclaimableBytes)} reclaimable</>}
            </div>
        </header>
    );
};

// Why Make active & delete rest is off beyond the selection count; undefined if not
const makeActiveBlocker = (detail, deletesOff) => {
    if (deletesOff) return VARIANT_DELETES_OFF;
    // No rating_key = no Plex item to promote against; mirrors the preview modal gate.
    if (!detail.bundle.rating_key)
        return 'Not in Plex — this bundle has no item to promote against';
    return undefined;
};

const DetailActionBar = ({
    detail,
    selectedPaths,
    setSelectedPaths,
    bloatInDetail,
    bulkBusy,
    setConfirmBulkDelete,
    setConfirmMakeActive,
    deletesOff,
}) => {
    const makeActiveOff = makeActiveBlocker(detail, deletesOff);
    const selectAllBloat = () => {
        const next = new Set(selectedPaths);
        for (const v of detail.variants) {
            if (isBloat(v)) next.add(v.path);
        }
        setSelectedPaths(next);
    };

    return (
        <div className="flex flex-wrap items-center gap-2 p-3 border-t border-border bg-surface-alt">
            <span className="text-xs text-fg-muted mr-auto">
                {selectedPaths.size > 0
                    ? `${selectedPaths.size} selected`
                    : `${bloatInDetail} bloat available`}
            </span>
            <Button variant="ghost" onClick={selectAllBloat} disabled={bloatInDetail === 0}>
                Select all bloat
            </Button>
            <LoadingButton
                loading={bulkBusy}
                loadingText="Deleting…"
                variant="danger"
                onClick={() => setConfirmBulkDelete(true)}
                disabled={deletesOff || selectedPaths.size === 0}
                title={deletesOff ? VARIANT_DELETES_OFF : undefined}
            >
                Delete selected
            </LoadingButton>
            <LoadingButton
                loading={bulkBusy}
                loadingText="Applying…"
                variant="primary"
                onClick={() => {
                    const [keepPath] = [...selectedPaths];
                    setConfirmMakeActive({ keepPath });
                }}
                disabled={selectedPaths.size !== 1 || Boolean(makeActiveOff)}
                title={makeActiveOff}
            >
                Make active &amp; delete rest
            </LoadingButton>
        </div>
    );
};

/** The right pane: the selected node's variants, their counts and its per-item actions. */
const BundleDetailPane = ({
    detail,
    selected,
    isMobile,
    selectNode,
    bundleTrees,
    staleByBundle,
    selectedPaths,
    setSelectedPaths,
    toggleSelect,
    setPreviewTarget,
    bulkBusy,
    setConfirmBulkDelete,
    setConfirmMakeActive,
    deletesOff,
}) => {
    const counts = detailCounts(detail, selected, bundleTrees, staleByBundle);
    return (
        <div className="flex flex-col min-w-0 min-h-0">
            {!detail ? (
                <div className="p-12 text-center text-fg-subtle">
                    Select an item on the left. Shows have chevrons to drill into seasons and
                    episodes.
                </div>
            ) : (
                <>
                    <DetailHeader
                        detail={detail}
                        selected={selected}
                        isMobile={isMobile}
                        selectNode={selectNode}
                        counts={counts}
                    />
                    <div className="flex-1 overflow-y-auto p-4">
                        {detail.variants.length === 0 ? (
                            <div className="text-center text-fg-subtle py-12">
                                No variants at this level.
                            </div>
                        ) : (
                            <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 gap-3">
                                {detail.variants.map(v => (
                                    <VariantTile
                                        key={v.path}
                                        variant={v}
                                        selected={selectedPaths.has(v.path)}
                                        onToggleSelect={toggleSelect}
                                        onPreview={variant =>
                                            setPreviewTarget({
                                                variant,
                                                bundle: detail.bundle,
                                            })
                                        }
                                    />
                                ))}
                            </div>
                        )}
                    </div>
                    {detail.variants.length > 0 && (
                        <DetailActionBar
                            detail={detail}
                            selectedPaths={selectedPaths}
                            setSelectedPaths={setSelectedPaths}
                            bloatInDetail={counts.bloatInDetail}
                            bulkBusy={bulkBusy}
                            setConfirmBulkDelete={setConfirmBulkDelete}
                            setConfirmMakeActive={setConfirmMakeActive}
                            deletesOff={deletesOff}
                        />
                    )}
                </>
            )}
        </div>
    );
};

export default BundleDetailPane;
