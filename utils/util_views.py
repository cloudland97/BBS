"""Discord views and modals for utility commands."""

import logging

import discord

from utils.cards import ACCENT_PANEL
from utils.i18n import t as _t
from utils.pubg_modal import PUBG_NICK_RE, BasePubgModal
from utils.ui_helpers import BotLayoutView, _interaction_gate, reply_expired
from utils.util_presenters import build_bbs_content, get_category_commands

logger = logging.getLogger(__name__)

_TTL = 600


class BBSButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"bbs:(?P<kind>tab|cmd):(?P<key>[a-z0-9_]+)",
):
    """/bbs panel button whose custom_id carries its action, so the panel survives restarts."""

    def __init__(self, button: discord.ui.Button, kind: str, key: str):
        super().__init__(button)
        self.kind = kind
        self.key = key

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(item, match["kind"], match["key"])

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        # Dynamic items never reach BotLayoutView.interaction_check (the view is rebuilt from the message).
        from commands_util import _CMD_NO_DEFER

        # Only fetching clicks count per user: the daily tab runs bbday; bbup/bbpg just open a panel.
        if self.kind == "tab":
            counts = self.key == "daily"
        else:
            counts = self.key not in _CMD_NO_DEFER
        # Feature clicks are named like the pre-2026-11-02 slash commands, so usage stays comparable.
        label = self.key if self.kind == "cmd" else f"ui:bbs:{self.key}"
        return await _interaction_gate(interaction, label, counts)

    async def callback(self, interaction: discord.Interaction):
        if self.kind == "tab":
            await self._on_tab(interaction)
            return
        from commands_util import _run_bbs_command

        # Clicked on a public message, i.e. the feed card: the reply closes itself later.
        # The /bbs panel is ephemeral and keeps its replies.
        message = interaction.message
        if message is None or message.flags.ephemeral:
            await _run_bbs_command(self.key, interaction, interaction.user.id)
            return
        from utils.cards import auto_close, close_later
        from utils.tasks import fire_and_forget

        sent: list = []
        token = auto_close.set(sent)
        try:
            await _run_bbs_command(self.key, interaction, interaction.user.id)
        finally:
            auto_close.reset(token)
        if sent:
            fire_and_forget(close_later(sent), "feed_card_auto_close")

    async def _on_tab(self, interaction: discord.Interaction):
        category = self.key
        if category not in get_category_commands():
            await reply_expired(interaction)
            return
        uid = interaction.user.id
        if category == "daily":
            try:
                await interaction.response.defer(ephemeral=True)
            except (discord.NotFound, discord.HTTPException):
                logger.warning("BBS tab defer failed (uid=%s target=%s)", uid, category)
                return
            try:
                await interaction.edit_original_response(view=BBSView(category))
            except Exception as e:
                logger.warning(
                    "BBS tab edit failed (uid=%s target=%s): %s %s",
                    uid,
                    category,
                    type(e).__name__,
                    e,
                )
            from commands_util import _run_bbs_command

            await _run_bbs_command("bbday", interaction, uid, predeferred=True)
            return

        try:
            await interaction.response.edit_message(view=BBSView(category))
        except (discord.NotFound, discord.HTTPException):
            logger.warning("BBS tab edit failed (uid=%s target=%s)", uid, category)


def _bbs_button(kind: str, key: str, label: str, style, emoji: str | None = None) -> BBSButton:
    button = discord.ui.Button(label=label, emoji=emoji, style=style, custom_id=f"bbs:{kind}:{key}")
    return BBSButton(button, kind, key)


class BBSView(BotLayoutView):
    """Tabbed /bbs panel as one V2 card; a tab click edits the card in place."""

    def __init__(self, category: str = "daily"):
        super().__init__(timeout=None)
        self._category = category
        self._build()

    def _build(self):
        category = self._category
        tabs = discord.ui.ActionRow()
        for value, emoji, i18n_key in (
            ("daily", "🌅", "bbs_cat_daily"),
            ("market", "📊", "bbs_cat_market"),
            ("sports", "⚽", "bbs_cat_sports"),
        ):
            style = (
                discord.ButtonStyle.primary if category == value else discord.ButtonStyle.secondary
            )
            tabs.add_item(_bbs_button("tab", value, _t(i18n_key), style, emoji))

        cmds = discord.ui.ActionRow()
        for i18n_key, cmd_key in get_category_commands()[category]:
            cmds.add_item(_bbs_button("cmd", cmd_key, _t(i18n_key), discord.ButtonStyle.primary))

        sub_row = discord.ui.ActionRow()
        sub_row.add_item(
            _bbs_button("cmd", "bbup", _t("bbs_btn_sub"), discord.ButtonStyle.secondary)
        )

        container = discord.ui.Container(accent_color=ACCENT_PANEL)
        container.add_item(discord.ui.TextDisplay("## " + _t("bbs_title").replace("**", "")))
        container.add_item(tabs)
        container.add_item(
            discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small)
        )
        container.add_item(discord.ui.TextDisplay(build_bbs_content(category)))
        container.add_item(cmds)
        container.add_item(sub_row)
        self.add_item(container)


class PubgNicknameModal(BasePubgModal):
    """Modal to collect Steam nickname for PUBG stats lookup."""

    async def on_submit(self, interaction: discord.Interaction):
        nick = self.nickname.value.strip()
        if not PUBG_NICK_RE.match(nick):
            await interaction.response.send_message(
                _t("pubg_invalid_nick"),
                ephemeral=True,
                delete_after=_TTL,
            )
            return
        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            from config import PUBG_API_KEY
            from utils.cards import send_card
            from utils.pubg import fetch_and_format_pubg, handle_pubg_error

            error_type, card = await fetch_and_format_pubg(nick, PUBG_API_KEY)
            if await handle_pubg_error(interaction, error_type):
                return
            # Webhook.send (followup) has no delete_after; schedule delete via delay.
            for sent in await send_card(interaction.followup, card):
                await sent.delete(delay=_TTL)
        except Exception as e:
            logger.error(
                "PUBG modal error (user=%s): %s %s",
                interaction.user.id,
                type(e).__name__,
                e,
            )
            # Webhook.send (followup) has no delete_after; schedule delete via delay.
            sent = await interaction.followup.send(
                _t("pubg_generic_error"),
                ephemeral=True,
            )
            await sent.delete(delay=_TTL)
