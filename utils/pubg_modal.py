import re

import discord

from utils.i18n import t as _t
from utils.ui_helpers import BotModal

PUBG_NICK_RE = re.compile(r"^[\w\-]{1,50}$")


class BasePubgModal(BotModal, title="PUBG Steam Nickname"):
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
