"""A workflow's pause admission view; the binding owns a print's continuation record."""
from typing import Any, Dict, Optional, Protocol


class PauseState(Protocol):
    def get_pause(self) -> Optional[Dict[str, Any]]:
        ...

    def set_pause(self, value: Optional[Dict[str, Any]]) -> None:
        ...
