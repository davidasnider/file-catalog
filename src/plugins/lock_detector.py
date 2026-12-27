import asyncio
import errno
import logging
from typing import Any, Dict

from src.core.analyzer_names import LOCK_DETECTOR_NAME
from src.core.file_lock import find_lock
from src.core.plugin_registry import AnalyzerBase, register_analyzer

logger = logging.getLogger(__name__)


@register_analyzer(name=LOCK_DETECTOR_NAME, depends_on=[], version="1.0")
class LockDetectorPlugin(AnalyzerBase):
    """Flags files that need a password to open, or may need one."""

    def should_run(
        self, file_path: str, mime_type: str, context: Dict[str, Any]
    ) -> bool:
        return not mime_type.startswith(("image/", "audio/", "video/"))

    async def analyze(
        self, file_path: str, mime_type: str, context: Dict[str, Any]
    ) -> Dict[str, Any]:
        try:
            lock = await asyncio.to_thread(find_lock, file_path)
        except Exception as e:
            # Fail if the system couldn't read the file, so the check is repeated.
            # Damaged files raise OSError too, but without a system error number, or
            # with EINVAL for an impossible position in the file.
            if isinstance(e, OSError) and e.errno not in (None, errno.EINVAL):
                raise
            # A damaged file isn't locked, and this step must not fail the document.
            logger.warning(f"Could not check whether {file_path} is locked: {e}")
            return {"lock": "", "reason": f"Could not be checked: {e}"}
        level, reason = lock or ("", "")
        return {"lock": level, "reason": reason}
