"""Objets partages par toute l'interface, créés une seule fois dans un ordre fixe."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Callable

from noor.core.costs import Pricing
from noor.core.engine import ChatEngine
from noor.core.store import Store
from noor.system import paths
from noor.system.config import Config


@dataclass
class AppContext:
    cfg: Config
    store: Store
    pricing: Pricing
    engine: ChatEngine
    actions: dict[str, Callable[..., None]] = field(default_factory=dict)
    modal_depth: int = 0
    hotkeys: dict[str, str] = field(default_factory=dict)  # raccourcis reellement actifs

    def action(self, name: str, *args):
        fn = self.actions.get(name)
        if fn:
            return fn(*args)
        return None

    @contextmanager
    def modal(self):
        """A utiliser autour des boites de dialogue : empeche la pilule de se replier."""
        self.modal_depth += 1
        try:
            yield
        finally:
            self.modal_depth -= 1

    def logo_path(self) -> str:
        custom = self.cfg.get("logo")
        return custom if custom and paths.Path(custom).exists() else str(paths.asset("noor_logo.png"))

    def face_path(self) -> str:
        custom = self.cfg.get("logo")
        return custom if custom and paths.Path(custom).exists() else str(paths.asset("noor_face.png"))

    def background_path(self) -> str:
        custom = self.cfg.get("chat_background")
        return custom if custom and paths.Path(custom).exists() else str(paths.asset("chat_background.jpg"))
