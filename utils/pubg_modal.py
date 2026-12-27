import re

import discord

from utils.i18n import t as _t
from utils.ui_helpers import BotModal

PUBG_NICK_RE = re.compile(r"^[\w\-]{1,50}$")


class BasePubgModal(BotModal):
    nickname = discord.ui.TextInput(
        label=_t("pubg_nick_label"),
        style=discord.TextStyle.short,
        placeholder=_t("pubg_nick_ph"),
        required=True,
        max_length=50,
    )

    def __init__(self, default: str | None = None):
        super().__init__(title=_t("pubg_modal_title"))
        self.nickname.default = default
