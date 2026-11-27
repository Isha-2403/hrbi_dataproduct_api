"""Thread-safe Singleton metaclass used for process-wide shared infrastructure."""

from __future__ import annotations

import logging
import threading
from typing import Any, ClassVar

from hrbi_api.common.logging_config import log_event


class SingletonMeta(type):
    """Create at most one instance per class for the life of the process.

    A warm Lambda container then reuses one database connection and one secrets cache. If ``__init__`` raises,
    nothing is cached and the next call tries again.
    """

    _instances: ClassVar[dict[type, Any]] = {}
    _lock: ClassVar[threading.RLock] = threading.RLock()

    def __call__(cls, *args: Any, **kwargs: Any) -> Any:
        """Return the class's one instance, creating it on first use."""
        instance = SingletonMeta._instances.get(cls)
        if instance is None:
            with SingletonMeta._lock:
                instance = SingletonMeta._instances.get(cls)
                if instance is None:
                    instance = super().__call__(*args, **kwargs)
                    SingletonMeta._instances[cls] = instance
                    log_event(logging.INFO, "singleton_created", singleton=cls.__name__)
        return instance

    @staticmethod
    def reset_instances(*classes: type) -> None:
        """Forget cached instances for the given classes, or for all when none are given."""
        with SingletonMeta._lock:
            if not classes:
                SingletonMeta._instances.clear()
                return
            for cls in classes:
                SingletonMeta._instances.pop(cls, None)
