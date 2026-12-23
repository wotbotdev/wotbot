"""Persistent generative WoT panels.

Exposes the shared document wrapper used by both ephemeral panels (the
``create_web_interface`` tool) and saved panels (the ``panels`` resource).
"""

from wotbot.panels.render import wrap_panel_document

__all__ = ["wrap_panel_document"]
