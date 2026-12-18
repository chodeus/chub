import { useState, useEffect, useRef } from 'react';
import { postersAPI } from '../../utils/api/posters.js';
import { jobsAPI } from '../../utils/api/jobs.js';
import { TERMINAL_STATUSES } from '../../utils/jobPoll.js';
import { formatBytes } from '../../utils/tools.js';
import { Modal } from '../../components/modals/Modal';
import { Button } from '../../components/ui/index.js';
import { variantSource } from './bundleTree.js';
import { VARIANT_DELETES_OFF } from './cleanarrRequests.js';

export const LiveLogModal = ({ jobId, onClose }) => {
    const [text, setText] = useState('');
    const [status, setStatus] = useState('running');
    const offsetRef = useRef(0);
    const preRef = useRef(null);

    const [prevJobId, setPrevJobId] = useState(jobId);
    if (prevJobId !== jobId) {
        setPrevJobId(jobId);
        setText('');
        setStatus('running');
    }

    useEffect(() => {
        if (!jobId) return undefined;
        let cancelled = false;
        let timer = null;
        let scrollTimer = null;
        offsetRef.current = 0;
        const poll = () =>
            jobsAPI
                .tailJobLog(jobId, offsetRef.current)
                .then(res => {
                    if (cancelled) return;
                    const data = res?.data || {};
                    if (data.lines) {
                        setText(prev => prev + data.lines);
                        offsetRef.current = data.next_offset ?? offsetRef.current;
                        scrollTimer = setTimeout(() => {
                            if (preRef.current)
                                preRef.current.scrollTop = preRef.current.scrollHeight;
                        }, 0);
                    }
                    if (data.status) setStatus(data.status);
                    if (TERMINAL_STATUSES.includes(data.status)) return;
                    timer = setTimeout(poll, 1500);
                })
                .catch(() => {
                    if (!cancelled) timer = setTimeout(poll, 3000);
                });
        poll();
        return () => {
            cancelled = true;
            if (timer) clearTimeout(timer);
            clearTimeout(scrollTimer);
        };
    }, [jobId]);

    const terminal = TERMINAL_STATUSES.includes(status);

    return (
        <Modal isOpen={!!jobId} onClose={onClose} size="large">
            <Modal.Header>Cleanup job #{jobId}</Modal.Header>
            <Modal.Body>
                <div className="flex flex-col gap-3">
                    <div className="text-sm text-fg-muted">
                        Status: <span className="font-medium text-fg">{status}</span>
                    </div>
                    <pre
                        ref={preRef}
                        className="text-xs font-mono bg-black/60 text-white p-3 rounded h-96 overflow-auto whitespace-pre-wrap"
                    >
                        {text || (terminal ? '(no output captured)' : 'Waiting for output…')}
                    </pre>
                </div>
            </Modal.Body>
            <Modal.Footer align="right">
                <Button variant="secondary" onClick={onClose}>
                    {terminal ? 'Close' : 'Hide (job keeps running)'}
                </Button>
            </Modal.Footer>
        </Modal>
    );
};

export const VariantPreviewModal = ({ target, onClose, onDelete, onSetActive, deletesOff }) => {
    if (!target) return null;
    const { variant, bundle } = target;
    const isPlex = variantSource(variant) === 'plex';
    const isActive = variant.active;
    const statusLabel = isPlex ? (
        <span className="text-fg-subtle">Plex default (read-only)</span>
    ) : isActive ? (
        <span className="text-success">Active</span>
    ) : (
        <span className="text-error">Bloat</span>
    );
    return (
        <Modal isOpen={!!target} onClose={onClose} size="large">
            <Modal.Header>{bundle?.title || variant.filename}</Modal.Header>
            <Modal.Body>
                <div className="flex flex-col gap-3">
                    <img
                        src={postersAPI.getPlexVariantUrl(variant.path)}
                        alt={variant.filename}
                        className="w-auto mx-auto rounded"
                        style={{ maxHeight: '60vh' }}
                    />
                    <div className="text-xs text-fg-muted font-mono break-all">{variant.path}</div>
                    <div className="text-sm">
                        {formatBytes(variant.size)} · {statusLabel}
                        {variant.cls?.context ? ` · ${variant.cls.context}` : ''}
                    </div>
                </div>
            </Modal.Body>
            <Modal.Footer align="right">
                {!isActive && bundle?.rating_key && (
                    <Button variant="primary" onClick={() => onSetActive(variant, bundle)}>
                        Make active in Plex
                    </Button>
                )}
                {!isActive && !isPlex && (
                    <Button
                        variant="danger"
                        onClick={() => onDelete(variant)}
                        disabled={deletesOff}
                        title={deletesOff ? VARIANT_DELETES_OFF : undefined}
                    >
                        Delete this variant
                    </Button>
                )}
                <Button variant="secondary" onClick={onClose}>
                    Close
                </Button>
            </Modal.Footer>
        </Modal>
    );
};
