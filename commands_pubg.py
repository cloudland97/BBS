"""PUBG subscription modal and manage view."""

import asyncio
import logging

import discord
from utils.database import record_subscription_event as _rec_sub

from utils.pubg import PUBG_API_ERROR, PUBG_MAX_SUBS
from utils.pubg_modal import PUBG_NICK_RE, BasePubgModal
from utils.cards import ACCENT_PUBG, Card, card_container, card_layout
from utils.i18n import t as _t
from utils.ui_helpers import owner_check, reply_expired, BotLayoutView
from utils.tasks import fire_and_forget

logger = logging.getLogger(__name__)


async def _refresh_view(view) -> None:
    """Rebuild *view* and push its buttons to the stored message, if any."""
    if view is None or view.is_finished():
        return  # an expired panel stays disabled with its notice
    build = getattr(view, "_build", None)
    if build is None:
        return
    try:
        build()
    except Exception as e:
        logger.debug("view rebuild failed: %s %s", type(e).__name__, e)
        return
    message = getattr(view, "message", None)
    if message is None:
        return
    try:
        await message.edit(view=view)
    except Exception as e:
        logger.debug("view message refresh failed: %s %s", type(e).__name__, e)


class _PubgSubModal(BasePubgModal):
    """Modal to collect Steam nickname for PUBG daily subscription."""

    def __init__(self, manage_view: "discord.ui.View"):
        super().__init__()
        self._manage_view = manage_view

    async def on_submit(self, interaction: discord.Interaction):
        nick = self.nickname.value.strip()
        # Validate before the API call: the nickname goes straight into the PUBG
        # query string, so unescaped input could smuggle extra parameters into an authenticated request.
        if not PUBG_NICK_RE.match(nick):
            await interaction.response.send_message(_t("pubg_invalid_nick"), ephemeral=True)
            return
        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            from config import PUBG_API_KEY
            from utils.pubg import fetch_pubg_player, add_pubg_subscription, pubg_wait_seconds

            uid = interaction.user.id
            player = await fetch_pubg_player(nick, PUBG_API_KEY)
            if player is PUBG_API_ERROR:
                if pubg_wait_seconds() > 0:
                    sec = max(pubg_wait_seconds(3), 5)
                    await interaction.followup.send(
                        f"\u23f3 {_t('pubg_rate_limited').format(sec=sec)}", ephemeral=True
                    )
                    return
                await interaction.followup.send(
                    f"\u26a0\ufe0f {_t('pubg_api_error')}", ephemeral=True
                )
                return
            if not player:
                await interaction.followup.send(f"\u274c {_t('pubg_not_found')}", ephemeral=True)
                return
            added = await asyncio.to_thread(
                add_pubg_subscription, uid, player["account_id"], player["nickname"]
            )
            if added:
                fire_and_forget(asyncio.to_thread(_rec_sub, uid, "pubg", "subscribe"), "_rec_sub")
            if not added:
                await interaction.followup.send(
                    _t("pubg_sub_full").format(max=_PubgManageView.MAX_SUBS),
                    ephemeral=True,
                )
                return
            await interaction.followup.send(
                f"\u2705 {_t('pubg_sub_on')} ({player['nickname']})",
                ephemeral=True,
            )
            # Re-render the manage panel: Add disables once the cap is reached.
            await _refresh_view(self._manage_view)
            try:
                from utils.cards import card_embed
                from utils.pubg import fetch_and_format_pubg

                error_type, card = await fetch_and_format_pubg(
                    player["nickname"], PUBG_API_KEY, player=player
                )
                if not error_type:
                    for content, embed in card_embed(card):
                        await interaction.user.send(content=content, embed=embed)
            except Exception as dm_err:
                logger.warning("PUBG initial stats DM failed: %s %s", type(dm_err).__name__, dm_err)
        except Exception as e:
            logger.warning("PUBG sub modal error: %s %s", type(e).__name__, e)
            await interaction.followup.send(
                _t("cmd_error"),
                ephemeral=True,
            )


class _PubgManageView(BotLayoutView):
    MAX_SUBS = PUBG_MAX_SUBS

    def __init__(self, user_id: int, parent_view: "discord.ui.View"):
        super().__init__(timeout=600)
        self._uid = user_id
        self._parent = parent_view
        self._build()

    def _build(self):
        """Redraw the whole card (text + buttons) so the nickname list follows adds/removes."""
        self.clear_items()
        from utils.pubg import get_pubg_subscriptions

        self.load_failed = False
        try:
            subs = get_pubg_subscriptions(self._uid)
        except Exception as e:
            logger.warning(
                "pubg panel: subscription load failed for %s: %s %s",
                self._uid,
                type(e).__name__,
                e,
            )
            self.load_failed = True
            subs = []
        add_btn = discord.ui.Button(
            label=_t("pubg_add_btn"),
            style=discord.ButtonStyle.success,
            # A failed load looks the same as zero subscriptions, so adding here
            # would let a user register a nickname they already have.
            disabled=self.load_failed or len(subs) >= self.MAX_SUBS,
        )
        add_btn.callback = self._on_add
        add_btn.rate_free = True  # opens a modal; the submit is what counts
        row = discord.ui.ActionRow(add_btn)
        if subs:
            stats_btn = discord.ui.Button(
                label=_t("pubg_stats_btn"),
                style=discord.ButtonStyle.primary,
            )
            stats_btn.callback = self._on_stats
            row.add_item(stats_btn)
            rm_btn = discord.ui.Button(
                label=_t("pubg_remove_btn"),
                style=discord.ButtonStyle.danger,
            )
            rm_btn.callback = self._on_remove
            rm_btn.rate_free = True
            row.add_item(rm_btn)
        if self.load_failed:
            nicks = _t("cmd_error")
        else:
            nicks = "\n".join(f"- {s['nickname']}" for s in subs) or _t("none_label")
        card = Card(
            ACCENT_PUBG,
            _t("pubg_manage_title").replace("**", ""),
            sections=[
                _t("pubg_manage_desc"),
                nicks
                if self.load_failed
                else _t("pubg_manage_subs").format(n=len(subs), max=self.MAX_SUBS) + "\n" + nicks,
            ],
        )
        self.add_item(card_container(card, [row]))

    async def _on_add(self, interaction: discord.Interaction):
        if not await owner_check(interaction, self._uid):
            return
        modal = _PubgSubModal(self)
        await interaction.response.send_modal(modal)

    async def _on_stats(self, interaction: discord.Interaction):
        if not await owner_check(interaction, self._uid):
            return
        await interaction.response.defer(thinking=True, ephemeral=True)
        from config import PUBG_API_KEY
        from utils.cards import send_card
        from utils.pubg import fetch_and_format_pubg, get_pubg_subscriptions, pubg_wait_seconds

        subs = get_pubg_subscriptions(self._uid)
        if not subs:
            await interaction.followup.send(_t("pubg_no_subs"), ephemeral=True)
            return
        for sub in subs:
            error_type, card = await fetch_and_format_pubg(sub["nickname"], PUBG_API_KEY)
            if not error_type and card:
                await send_card(interaction.followup, card)
            elif error_type == "rate_limited":
                sec = max(pubg_wait_seconds(3), 5)
                await interaction.followup.send(
                    f"⚠️ **{sub['nickname']}**\n⏳ {_t('pubg_rate_limited').format(sec=sec)}",
                    ephemeral=True,
                )
            elif error_type:
                await interaction.followup.send(
                    f"⚠️ **{sub['nickname']}**\n{_t('pubg_api_error')}",
                    ephemeral=True,
                )

    async def _on_remove(self, interaction: discord.Interaction):
        if not await owner_check(interaction, self._uid):
            return
        from utils.pubg import get_pubg_subscriptions

        subs = get_pubg_subscriptions(self._uid)
        if not subs:
            await interaction.response.send_message(_t("pubg_no_subs"), ephemeral=True)
            return
        options = [discord.SelectOption(label=s["nickname"], value=s["nickname"]) for s in subs]
        select = discord.ui.Select(placeholder=_t("pubg_remove_placeholder"), options=options)
        uid = self._uid

        manage_view = self

        async def _remove_cb(inner: discord.Interaction):
            if not await owner_check(inner, uid):
                return
            if select.disabled:  # a second pick dispatched before stop() below
                await reply_expired(inner)
                return
            from utils.pubg import remove_pubg_subscription_by_nickname

            nick = select.values[0]
            select.disabled = True
            await asyncio.to_thread(remove_pubg_subscription_by_nickname, uid, nick)
            fire_and_forget(asyncio.to_thread(_rec_sub, uid, "pubg", "unsubscribe"), "_rec_sub")
            view.stop()
            await inner.response.send_message(_t("pubg_removed").format(nick=nick), ephemeral=True)
            if view.message is not None:
                try:
                    await view.message.edit(view=view)
                except (discord.NotFound, discord.HTTPException) as e:
                    logger.debug("remove select disable failed: %s %s", type(e).__name__, e)
            await _refresh_view(manage_view)

        select.callback = _remove_cb
        select.rate_free = True
        card = Card(
            ACCENT_PUBG,
            _t("pubg_manage_title").replace("**", ""),
            sections=[_t("pubg_select_remove")],
        )
        (view,) = card_layout(card, rows=[discord.ui.ActionRow(select)])
        await interaction.response.send_message(view=view, ephemeral=True)
        view.message = await interaction.original_response()
