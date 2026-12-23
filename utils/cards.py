"""Shared card model: one Card renders as a Components V2 layout (replies) or a classic embed (DMs)."""

import asyncio
from contextvars import ContextVar
from dataclasses import dataclass, field

import discord

from utils.ui_helpers import BotLayoutView

ACCENT_MARKET = 0x3BA55D
ACCENT_SPURS = 0x132257
ACCENT_F1 = 0xE10600
ACCENT_KOR = 0xCD2E3A
ACCENT_MSTR = 0xF7931A
ACCENT_ARK = 0x2E8B57
ACCENT_MORNING = 0xF5A623
ACCENT_BLUEARCHIVE = 0xFF8FB1
ACCENT_BOOTH = 0xFC4D50
ACCENT_PUBG = 0xF2A900
ACCENT_PANEL = 0x5865F2

# Discord limits: V2 text across a message, V2 component count, embed description.
_V2_TEXT_LIMIT = 4000
_V2_COMPONENT_LIMIT = 40
_EMBED_DESC_LIMIT = 4096
_VIEW_TIMEOUT = 600


@dataclass
class Card:
    accent: int
    title: str
    subtitle: str = ""
    sections: list[str] = field(default_factory=list)
    summary: str = ""
    # Sent as a separate silent plain message after the embed: Discord does not unfurl
    # URLs in a message that carries a bot embed, so previews need their own message.
    links: list[str] = field(default_factory=list)


def heading(line: str) -> str:
    """Section heading from a bold i18n title line: '🏆 **X**' -> '### 🏆 X'."""
    return "### " + line.replace("**", "").strip()


def as_section(block: str) -> str:
    """Card section from a text block whose first line is its title."""
    head, _, body = block.partition("\n")
    return heading(head) + ("\n" + body if body else "")


def _pieces(sections: list[str], limit: int) -> list[str]:
    """Split any section longer than limit by lines, so no data is dropped."""
    from utils.delivery import split_message

    out: list[str] = []
    for section in sections:
        out.extend([section] if len(section) <= limit else split_message(section, limit))
    return out


def _pack(sections: list[str], head_len: int, limit: int, max_per_page: int, sep_len: int):
    """Greedy page fill: the head text sits on page one, every page stays under limit."""
    pages: list[list[str]] = [[]]
    used = head_len
    for piece in _pieces(sections, limit - head_len):
        cost = len(piece) + sep_len
        if pages[-1] and (used + cost > limit or len(pages[-1]) >= max_per_page):
            pages.append([])
            used = 0
        pages[-1].append(piece)
        used += cost
    return pages


def _head(card: Card) -> str:
    return f"## {card.title}" + (f"\n-# {card.subtitle}" if card.subtitle else "")


def _container(
    card: Card,
    sections: list[str],
    head: str,
    rows: list[discord.ui.ActionRow],
    accessories: dict[int, discord.ui.Item] | None = None,
) -> discord.ui.Container:
    container = discord.ui.Container(accent_color=card.accent)
    if head:
        container.add_item(discord.ui.TextDisplay(head))
    for pos, section in enumerate(sections):
        if head or pos > 0:
            container.add_item(
                discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small)
            )
        accessory = (accessories or {}).get(pos)
        if accessory is None:
            container.add_item(discord.ui.TextDisplay(section))
        else:
            container.add_item(discord.ui.Section(section, accessory=accessory))
    for row in rows:
        container.add_item(row)
    return container


def card_container(
    card: Card,
    rows: list[discord.ui.ActionRow] | None = None,
    accessories: dict[int, discord.ui.Item] | None = None,
) -> discord.ui.Container:
    """One unsplit container, for a panel whose own LayoutView holds state; caller keeps it short.
    accessories maps a section index to a button shown beside that section."""
    return _container(card, card.sections, _head(card), rows or [], accessories)


def card_layout(
    card: Card,
    *,
    rows: list[discord.ui.ActionRow] | None = None,
    view_cls: type[discord.ui.LayoutView] = BotLayoutView,
) -> list[discord.ui.LayoutView]:
    """Render as V2 layout views (more than one only when limits force a split); rows go on the last."""
    rows = rows or []
    head = _head(card)
    row_cost = sum(1 + len(r.children) for r in rows)
    # Container + header text, then a separator + text per section.
    max_per_page = max(1, (_V2_COMPONENT_LIMIT - 2 - row_cost) // 2)
    pages = _pack(card.sections, len(head), _V2_TEXT_LIMIT, max_per_page, 0)

    views: list[discord.ui.LayoutView] = []
    for idx, page in enumerate(pages):
        last = idx == len(pages) - 1
        container = _container(card, page, head if idx == 0 else "", rows if last else [])
        view = view_cls(timeout=_VIEW_TIMEOUT)
        view.add_item(container)
        views.append(view)
    return views


async def send_card(
    followup, card: Card, *, rows: list[discord.ui.ActionRow] | None = None
) -> list:
    """Send a card as ephemeral V2 followup messages; returns the sent messages."""
    views = card_layout(card, rows=rows)
    sent = []
    for view in views:
        sent.append(await followup.send(view=view, ephemeral=True))
    if rows:
        # Rows sit on the last page only; the other pages have nothing to expire.
        views[-1].message = sent[-1]
    bucket = auto_close.get()
    if bucket is not None:
        bucket.extend(sent)
    return sent


# Set by a caller that wants the cards sent under it collected for close_later.
auto_close: ContextVar[list | None] = ContextVar("auto_close", default=None)
# Under the 15 min life of an interaction token, which the delete needs.
AUTO_CLOSE_S = 600


async def close_later(messages: list, delay: float = AUTO_CLOSE_S) -> None:
    """Delete ephemeral followups after *delay*, so a card opened from the feed stops burying it."""
    await asyncio.sleep(delay)
    for message in messages:
        try:
            await message.delete()
        except discord.HTTPException:
            pass


def card_embed(card: Card) -> list[tuple[str | None, discord.Embed]]:
    """Render as (content, embed) parts; content is the push preview line on the first part only."""
    head = f"-# {card.subtitle}\n" if card.subtitle else ""
    pages = _pack(card.sections, len(head), _EMBED_DESC_LIMIT, len(card.sections) or 1, 1)
    parts: list[tuple[str | None, discord.Embed]] = []
    for idx, page in enumerate(pages):
        desc = (head if idx == 0 else "") + "\n".join(page)
        # Discord rejects the whole message past 256 title / 2000 content chars.
        embed = discord.Embed(
            title=card.title[:256] if idx == 0 else None, description=desc, color=card.accent
        )
        parts.append(((card.summary or card.title)[:2000] if idx == 0 else None, embed))
    return parts


def card_messages(card: Card) -> list[dict]:
    """channel.send kwargs for a DM card: embed parts, then the link-preview messages (silent)."""
    msgs: list[dict] = [{"content": c, "embed": e} for c, e in card_embed(card)]
    batch: list[str] = []
    for url in card.links:
        if batch and len("\n".join([*batch, url])) > 1900:
            msgs.append({"content": "\n".join(batch), "silent": True})
            batch = []
        batch.append(url)
    if batch:
        msgs.append({"content": "\n".join(batch), "silent": True})
    return msgs
