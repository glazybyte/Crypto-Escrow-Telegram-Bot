import asyncio
from decimal import Decimal
from html import escape

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import CallbackContext

from globalState import GlobalState
from imports import payouts
from imports.utils import log_message
from imports.wallet_utils import escrow_balance
from datetime import datetime

def percent(value):
    return f"{(Decimal(value or 0) * 100).normalize():f}%"

async def trade_text(bot_state, action_id, details):
    def e(value):
        return escape(str(value))
    currency = e(details['currency'])
    lines = [
        f"<b>{'Trade' if payouts.is_trade_id(action_id) else 'Shop order'}</b> <code>{e(action_id)}</code>",
        "━━━━⍟𝗘𝘀𝗰𝗿𝗼𝘄 𝗦𝗵𝗶𝗲𝗹𝗱⍟━━━━",
        f"<b>Started:</b> {datetime.fromtimestamp(details['timestamp']).strftime('%Y-%m-%d %H:%M:%S')}",
        f"<b>Status:</b> {e(details['status'])}",
        f"<b>Buyer:</b> {e(details['buyer_username'])} (<code>{e(details['buyer'])}</code>)",
        f"<b>Seller:</b> {e(details['seller_username'])} (<code>{e(payouts.seller_of(bot_state, details))}</code>)",
    ]
    if details.get('sellerAddress'):
        lines.append(f"<b>Seller address:</b> <code>{e(details['sellerAddress'])}</code>")
    if details.get('brokerTrade'):
        lines.append(f"<b>Broker:</b> {e(details['broker_username'])} (<code>{e(details['broker'])}</code>)")
        if details.get('brokerAddress'):
            lines.append(f"<b>Broker address:</b> <code>{e(details['brokerAddress'])}</code>")
    if details.get('item_id'):
        lines.append(f"<b>Item ID:</b> <code>{e(details['item_id'])}</code> x{e(details['itemAmount'])}")
    lines.append(f"\n<b>Amount:</b> {e(details['tradeAmount'])} {currency}")
    lines.append(f"<b>Escrow fee:</b> {e(details['fee'])} ({percent(details['fee_percentage'])})")
    if details.get('brokerTrade'):
        lines.append(f"<b>Broker fee:</b> {e(details['broker_fee'])} ({percent(details['broker_fee_percentage'])})")
    if details.get('ourAddress'):
        lines.append(f"<b>Escrow wallet:</b> <code>{e(details['ourAddress'])}</code>")
        try:
            balance = await asyncio.to_thread(escrow_balance, details['ourAddress'], details['currency'])
            lines.append(f"<b>Holds now:</b> {balance.normalize():f} {currency}")
        except Exception as error:
            log_message(f"Balance check failed for {details['ourAddress']}: {error}", "error_log", True)
            lines.append("<b>Holds now:</b> could not be checked")
    if details.get('needs_owner'):
        lines.append(f"\n<b>Needs you:</b> {e(details['needs_owner'])}")
    payout = details.get('payout')
    if payout:
        lines.append(f"\n<b>Payout:</b> {e(payout['kind'])} to <code>{e(payout['to'])}</code>, {e(payout['state'])}")
        if payout['error']:
            lines.append(f"<b>Problem:</b> {e(payout['error'])}")
        if payouts.last_hash(payout):
            lines.append(e(payouts.tx_link(details['currency'], payouts.last_hash(payout))))
    if payouts.is_trade_id(action_id):
        done = sum(details.get(f"step{step}") == "done" for step in range(1, 11))
        lines.append(f"\n<b>Steps:</b> {done}/10")
        lines.append(f"<b>Agreement:</b>\n{e(details['tradeDetails'])}")
    return "\n".join(lines)

async def execute(update: Update, context: CallbackContext,bot_state: GlobalState) -> None:
    if str(update.message.from_user.id) not in [bot_state.config['bot_owner']] + bot_state.config['bot_moderators']:
        return  # Not authorized
    if not context.args:
        await update.message.reply_text("Please provide an trade ID.\n /ti <trade_id>")
        return
    selection = context.args[0]
    if selection.startswith(("TRADE", "TXID")):
        details = payouts.load(bot_state, selection)
        if not details:
            await update.message.reply_text("Trade not found")
            return
        await update.message.reply_text(await trade_text(bot_state, selection, details), parse_mode=ParseMode.HTML)
    elif selection.startswith("ITEM"):
        itemDetails = bot_state.get_item_details(selection)
        if not itemDetails or len(itemDetails)<=2:
            await update.message.reply_text("Item not found")
            return
        item_message = (
            f"*Item Details*\n"
            f"━━━━⍟𝗘𝘀𝗰𝗿𝗼𝘄 𝗦𝗵𝗶𝗲𝗹𝗱⍟━━━━\n\n"
            f"*Title:* {itemDetails['title']}\n"
            f"*Description:* {itemDetails['description']}\n"
            f"*Type:* {itemDetails['type']}\n"
            f"*Seller:* {itemDetails['seller']}\n"
            f"*Stock:* {itemDetails['stock']}\n"
            f"*Locked Stock:* {itemDetails['lockedStock']}\n"
            f"*Buyable Stock:* {itemDetails['stock']-itemDetails['lockedStock']}\n"
            f"*Price:* `{itemDetails['price']}` *{itemDetails['currency']}*\n"
            f"*Seller Address:* `{itemDetails['sellerAddress']}`\n\n"
            f"*Tags:* {itemDetails['tags']}\n"
            f"━━━━⍟𝗘𝘀𝗰𝗿𝗼𝘄 𝗦𝗵𝗶𝗲𝗹𝗱⍟━━━━\n"
        )
        
        await update.message.reply_text(item_message, parse_mode=ParseMode.MARKDOWN)
description = "Display Information about a trade or transaction"
aliases = ['/tradeinfo', '/ti']
enabled = False
hidden = True
OperaterCommand = False
