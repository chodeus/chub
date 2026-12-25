# api/queue.py

from typing import Any

from fastapi import APIRouter, Request

from backend.api.utils import get_module_logger, ok
from backend.modules.queue_cleanarr import QueueCleanarr

router = APIRouter(prefix="/api/queue", tags=["Queue"])


@router.get("/stuck")
def get_stuck_downloads(request: Request) -> Any:
    """Every stuck download of the selected instances, judged now as a dry run does."""
    logger = get_module_logger(request, "queue_cleanarr")
    logger.info("Reading the queues for the Stuck Downloads page; nothing is moved.")
    module = QueueCleanarr(logger=logger)
    found, unread = module.clean(dry_run=True)
    downloads = [
        {"instance": instance, **download}
        for instance, results in found.items()
        for download in results
    ]
    return ok(
        message="Stuck downloads read",
        data={
            "downloads": downloads,
            "read": list(found),
            "unread": unread,
            "unusable": module.unusable_instances(),
            "instances_selected": bool(module.config.instances),
            "dry_run": module.config.dry_run,
        },
    )
