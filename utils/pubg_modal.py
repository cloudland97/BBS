"""Shared PUBG modal base class (discord UI — not imported by utils/__init__)."""

import re

import discord

from utils.i18n import t as _t
from utils.ui_helpers import BotModal

# Steam nickname validation for every entry point (/bbs PUBG button, subscribe modal);
# it lives here so utils/ never imports commands_* at module level.
PUBG_NICK_RE = re.compile(r"^[\w\-]{1,50}$")


class BasePubgModal(BotModal, title="PUBG Steam Nickname"):
    """Shared base modal with a localized Steam nickname TextInput; subclasses implement on_submit."""

    nickname = discord.ui.TextInput(
        label="Steam Nickname",
        style=discord.TextStyle.short,
        placeholder="e.g. dnalduolc",
        required=True,
        max_length=50,
    )

    def __init__(self, default: str | None = None):
        super().__init__(title=_t("pubg_modal_title"))
        self.nickname.label = _t("pubg_nick_label")
        self.nickname.placeholder = _t("pubg_nick_ph")
        self.nickname.default = default
