/** The tree and detail panes side by side; on mobile, one at a time by the selection. */
const CleanarrSplit = ({ isMobile, selected, treePane, detailPane }) => (
    <section
        className="rounded-xl border border-border overflow-hidden bg-surface"
        style={{ boxShadow: '0 2px 16px -8px rgba(0,0,0,.6)' }}
    >
        <div
            className="grid"
            style={{
                gridTemplateColumns: isMobile ? '1fr' : '560px 1fr',
                // Desktop caps the panel near the viewport so a long list scrolls in its pane (the
                // minmax(0, 1fr) row holds the columns to that height); mobile has no cap, so the page scrolls.
                gridTemplateRows: isMobile ? undefined : 'minmax(0, 1fr)',
                maxHeight: isMobile ? undefined : 'calc(100vh - 150px)',
            }}
        >
            {/* Left pane — hidden on mobile when a node is selected */}
            {(!isMobile || !selected) && treePane}
            {/* Right pane — on mobile, only rendered when a node is selected */}
            {(!isMobile || selected) && detailPane}
        </div>
    </section>
);

export default CleanarrSplit;
