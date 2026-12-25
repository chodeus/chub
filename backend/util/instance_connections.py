"""A sync's instances: which to read, their clients, and the errors a sync raises."""

import threading
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Union

from backend.util.arr import (
    ARRAuthenticationError,
    ARRConnectionError,
    create_arr_client,
)
from backend.util.config import ChubConfig
from backend.util.instance_names import arr_kind
from backend.util.logger import Logger
from backend.util.plex import PlexClient
from backend.util.public_error import PublicError


# Custom exceptions
class ConnectorError(PublicError):
    """Base exception for connector operations"""

    public = "sync error"


class InstanceConfigError(ConnectorError):
    """Raised when instance configuration is invalid"""

    public = "invalid instance settings"


class DatabaseSyncError(ConnectorError):
    """Raised when database synchronization fails"""

    public = "database sync failed"


class ConnectionPoolError(ConnectorError):
    """Raised when connection pool operations fail"""

    public = "could not connect"


@dataclass
class InstanceConfig:
    """Validated instance configuration"""

    name: str
    type: str  # 'radarr', 'sonarr', 'plex'
    url: str
    api_key: str
    libraries: Optional[List[str]] = None  # For Plex instances


class InstanceParser:
    """Parses and validates instance configurations"""

    @staticmethod
    def parse_instance_map(
        instance_map: Dict[str, Any], config: ChubConfig
    ) -> Dict[str, List[InstanceConfig]]:
        """
        Parse instance_map into validated InstanceConfig objects.

        Expected formats:
        - {'arrs': ['Radarr Test', 'Sonarr Test'], 'plex': {'plex_1': ['Test Movies', 'Test TV Shows']}}
        - {'plex': {'plex_1': {'library_names': ['Test Movies', 'Test TV Shows']}}}
        - {'arrs': ['Radarr Test']}
        """
        parsed_instances = {"arr": [], "plex": []}
        # Parse ARR instances
        arr_names = instance_map.get("arrs", [])
        if arr_names:
            parsed_instances["arr"] = InstanceParser._parse_arr_instances(
                arr_names, config
            )

        # Parse Plex instances
        plex_map = instance_map.get("plex", {})
        if plex_map:
            parsed_instances["plex"] = InstanceParser._parse_plex_instances(
                plex_map, config
            )
        return parsed_instances

    @staticmethod
    def _parse_arr_instances(
        arr_names: List[str], config: ChubConfig
    ) -> List[InstanceConfig]:
        """Parse ARR instance names into InstanceConfig objects"""
        instances = []

        for instance_name in arr_names:
            instance_type = arr_kind(config.instances, instance_name)
            if not instance_type:
                raise InstanceConfigError(
                    f"ARR instance '{instance_name}' not found in config"
                )
            instance_config = getattr(config.instances, instance_type)[instance_name]

            if not getattr(instance_config, "enabled", True):
                continue

            if not instance_config.url or not instance_config.api:
                raise InstanceConfigError(
                    f"ARR instance '{instance_name}' missing URL or API key"
                )

            instances.append(
                InstanceConfig(
                    name=instance_name,
                    type=instance_type,
                    url=instance_config.url,
                    api_key=instance_config.api,
                )
            )

        return instances

    @staticmethod
    def _parse_plex_instances(
        plex_map: Dict[str, Union[List[str], Dict[str, List[str]]]], config: ChubConfig
    ) -> List[InstanceConfig]:
        """
        Parse Plex instance map into InstanceConfig objects.

        Supports two formats:
        - {'plex_1': ['Test Movies', 'Test TV Shows']}  # Simple list
        - {'plex_1': {'library_names': ['Test Movies', 'Test TV Shows']}}  # Dict format
        """
        instances = []
        for instance_name, plex_config in plex_map.items():
            if instance_name not in config.instances.plex:
                raise InstanceConfigError(
                    f"Plex instance '{instance_name}' not found in config"
                )

            plex_instance_config = config.instances.plex[instance_name]

            if not getattr(plex_instance_config, "enabled", True):
                continue

            if not plex_instance_config.url or not plex_instance_config.api:
                raise InstanceConfigError(
                    f"Plex instance '{instance_name}' missing URL or API key"
                )

            # Extract library names from different formats
            library_names = []
            if isinstance(plex_config, list):
                # Simple format: {'plex_1': ['Movies', 'TV Shows']}
                library_names = plex_config
            elif isinstance(plex_config, dict):
                # Dict format: {'plex_1': {'library_names': ['Movies', 'TV Shows']}}
                library_names = plex_config.get("library_names", [])
            else:
                raise InstanceConfigError(
                    f"Invalid format for Plex instance '{instance_name}'. Expected list or dict with 'library_names'"
                )

            instances.append(
                InstanceConfig(
                    name=instance_name,
                    type="plex",
                    url=plex_instance_config.url,
                    api_key=plex_instance_config.api,
                    libraries=library_names,
                )
            )

        return instances


class ConnectionManager:
    """Manages connections with connection pooling and retry logic"""

    def __init__(self, logger: Logger):
        self.logger = logger
        self._lock = threading.Lock()
        self._connections = {}

    @contextmanager
    def get_arr_client(self, instance_config: InstanceConfig):
        """Get ARR client with connection management"""
        cache_key = f"{instance_config.type}:{instance_config.name}"

        try:
            with self._lock:
                if cache_key not in self._connections:
                    arr_logger = self.logger.get_adapter(
                        f"{instance_config.type}:{instance_config.name}"
                    )
                    client = create_arr_client(
                        instance_config.url, instance_config.api_key, arr_logger
                    )

                    if not client or not client.is_connected():
                        raise ConnectionPoolError(
                            f"Failed to connect to {instance_config.type} instance '{instance_config.name}'"
                        )

                    self._connections[cache_key] = client

            yield self._connections[cache_key]

        except (ARRConnectionError, ARRAuthenticationError) as e:
            with self._lock:
                self._connections.pop(cache_key, None)
            raise ConnectionPoolError(f"ARR connection failed: {e}")
        except Exception as e:
            self.logger.error(f"Unexpected error with ARR client {cache_key}: {e}")
            raise

    @contextmanager
    def get_plex_client(self, instance_config: InstanceConfig):
        """Get Plex client with connection management"""
        cache_key = f"plex:{instance_config.name}"

        try:
            with self._lock:
                if cache_key not in self._connections:
                    plex_logger = self.logger.get_adapter(instance_config.name)
                    client = PlexClient(
                        instance_config.url, instance_config.api_key, plex_logger
                    )

                    if not client.is_connected():
                        raise ConnectionPoolError(
                            f"Failed to connect to Plex instance '{instance_config.name}'"
                        )

                    self._connections[cache_key] = client

            yield self._connections[cache_key]

        except Exception as e:
            with self._lock:
                self._connections.pop(cache_key, None)
            raise ConnectionPoolError(f"Plex connection failed: {e}")

    def close_all_connections(self):
        """Close all cached connections"""
        with self._lock:
            for key, client in self._connections.items():
                try:
                    if hasattr(client, "session") and client.session:
                        client.session.close()
                except Exception:  # noqa: S110 -- best-effort cleanup
                    pass
            self._connections.clear()
