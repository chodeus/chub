"""The module run that follows an *arr import: Tagarr, two minutes later."""

from typing import Any, Dict, Optional, Set

from backend.util.config import ChubConfig
from backend.util.webhook_processor import _MEDIA_BLOCKS, WebhookProcessor, media_block_of

TAGARR_DELAY_SECONDS = 120


def _tagged(config: ChubConfig, kind: Optional[str]) -> Set[str]:
    """The app's instances that Tagarr tags; none while it is not set to run after an import."""
    if not kind or not config.tagarr.run_after_import:
        return set()
    return set(config.tagarr.instances or ()) & set(getattr(config.instances, kind))


def tagged_instances(config: ChubConfig, data: Dict[str, Any]) -> Set[str]:
    """_tagged() for the app that sent the import."""
    return _tagged(config, _MEDIA_BLOCKS.get(media_block_of(data)))


def follows_replaced_files(config: ChubConfig, kind: str, name: str) -> bool:
    """Whether the instance's webhook must also tell of a replaced file: Tagarr runs after its imports."""
    return name in _tagged(config, kind)


def sent_by_one_of(tagged: Set[str], logger: Any, data: Dict[str, Any], client_info: Optional[dict]) -> bool:
    """Whether one of ``tagged`` sent the import; True too when the sender is unclear, not when it is turned off."""
    sender = WebhookProcessor(logger).sender(data, client_info)
    if sender["found"]:
        return sender["name"] in tagged
    return not sender.get("disabled")
