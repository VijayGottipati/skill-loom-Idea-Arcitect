"""
SCOPE Mirror (evolution engine) — thin re-export for repo-root discovery.

Full implementation: `app.services.mirror_service`
"""

from app.services.mirror_service import (
    MirrorServiceError,
    background_run_scope_mirror,
    read_tier2_scaling_log_tail,
    run_scope_mirror,
)

__all__ = [
    "MirrorServiceError",
    "background_run_scope_mirror",
    "read_tier2_scaling_log_tail",
    "run_scope_mirror",
]
