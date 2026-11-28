"""Provider registry — routes kill descriptors to the right CostProvider.

Maps the ``type`` field in a kill descriptor (or the ``cloud`` field in an
Account) to a CostProvider instance.  The ``http_callback`` type is handled
by HttpCallbackProvider and works for any cloud.
"""

from __future__ import annotations

import importlib
import logging
from typing import Any

from providers.base import CostProvider, KillResult

log = logging.getLogger("killswitch.providers.registry")

# Lazy-instantiated singletons
_instances: dict[str, CostProvider] = {}

# cloud key -> (module, class); imported lazily so unused SDKs never load.
_PROVIDER_CLASSES: dict[str, tuple[str, str]] = {
    "gcp": ("providers.gcp", "GcpProvider"),
    "openstack": ("providers.openstack", "OpenStackProvider"),
    "aws": ("providers.aws", "AwsProvider"),
    "cloudflare": ("providers.cloudflare", "CloudflareProvider"),
    "generic": ("providers.http_callback", "HttpCallbackProvider"),
    "http_callback": ("providers.http_callback", "HttpCallbackProvider"),
}

# GCP-native kill types map to the gcp provider
_GCP_KILL_TYPES = frozenset({"cloud_run", "cloud_scheduler", "gce", "gke"})


def _get_provider(cloud: str) -> CostProvider:
    """Get or create a CostProvider instance for a cloud key."""
    if cloud in _instances:
        return _instances[cloud]

    if cloud not in _PROVIDER_CLASSES:
        log.warning(f"Unknown cloud provider: {cloud}, falling back to http_callback")
    module_name, class_name = _PROVIDER_CLASSES.get(cloud, _PROVIDER_CLASSES["http_callback"])
    _instances[cloud] = getattr(importlib.import_module(module_name), class_name)()
    return _instances[cloud]


def kill_job(kill_descriptor: dict[str, Any], reason: str) -> KillResult:
    """Route a kill descriptor to the appropriate provider and execute.

    The ``type`` field in the descriptor selects the provider:
    - "http_callback" → HttpCallbackProvider (portable, any cloud)
    - "cloud_run" / "cloud_scheduler" / "gce" / "gke" → GcpProvider
    - "openstack" → OpenStackProvider
    - "ec2" → AwsProvider
    - "cloudflare" → CloudflareProvider
    """
    kill_type = kill_descriptor.get("type", "http_callback")

    cloud_key = "aws" if kill_type == "ec2" else ("gcp" if kill_type in _GCP_KILL_TYPES else kill_type)

    provider = _get_provider(cloud_key)
    return provider.kill_job(kill_descriptor, reason)


def fetch_billed_costs(cloud: str, project_id: str, since, until) -> list:
    """Fetch billed costs from a cloud provider's billing API."""
    provider = _get_provider(cloud)
    return provider.fetch_billed_costs(project_id, since, until)
