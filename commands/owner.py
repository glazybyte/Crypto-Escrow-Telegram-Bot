"""Commands for the bot owner to fix trades whose money is stuck. Everyone else gets no reply."""
import asyncio
import re
from functools import wraps

from telegram import Update
from telegram.ext import CallbackContext

from commands.cancel import close_trade
from globalState import GlobalState
from imports import payouts
from imports.utils import can_pay_to, log_message
from imports.wallet_utils import escrow_balance

ID_PATTERN = re.compile(r'^(TRADE|TXID)\d{12}$')

def owner_only(command):
    @wraps(command)
    async def wrapper(update: Update, context: CallbackContext, bot_state: GlobalState) -> None:
        if not update.message or str(update.message.from_user.id) != str(bot_state.config.get('bot_owner')):
            return
        await command(update, context, bot_state)
    return wrapper

async def read_args(update, context, bot_state, usage):
    """Splits off a trailing 'confirm' and loads the trade. Returns (id, details, other args, confirmed) or None after replying."""
    args = list(context.args or [])
    confirmed = len(args) > 1 and args[-1].lower() == 'confirm'
    if confirmed:
        args.pop()
    if not args or not ID_PATTERN.match(args[0]):
        await update.message.reply_text(f"Usage: {usage}")
        return None
    details = payouts.load(bot_state, args[0])
    if not details:
        await update.message.reply_text("Trade not found")
        return None
    return args[0], details, args[1:], confirmed

async def wallet_text(details):
    if not details.get('ourAddress'):
        return "no escrow wallet"
    try:
        balance = await asyncio.to_thread(escrow_balance, details['ourAddress'], details['currency'])
        return f"{balance.normalize():f} {details['currency']}"
    except Exception as e:
        log_message(f"Balance check failed for {details['ourAddress']}: {e}", "error_log", True)
        return "could not be checked"

async def pay(update, context, bot_state, kind, action_id, details, to, confirmed, command):
    reason = payouts.blocked_reason(action_id, details, kind, by_owner=True)
    if reason:
        await update.message.reply_text(reason)
        return
    if not confirmed:
        last = details.get('payout') or {}
        text = (
            f"{kind.capitalize()} {action_id}?\n\n"
            f"Status: {details['status']}\n"
            f"In the escrow wallet: {await wallet_text(details)}\n"
        )
        if kind == 'release':
            text += f"Trade amount: {details['tradeAmount']} (escrow fee {details['fee']}, broker fee {details.get('broker_fee', 0)})\nSeller gets the rest at: {to or 'address missing'}\n"
        else:
            text += f"Everything in the wallet, minus network fees, goes to: {to}\n"
        if last:
            text += f"Last attempt: {last['kind']} to {last['to']}, {last['state']}. {last['error']}\n"
        await update.message.reply_text(f"{text}\nThis can't be undone. To go ahead send:\n{command} confirm")
        return
    reason = payouts.start_payout(bot_state, context.bot, action_id, kind, to, by_owner=True)
    if reason:
        await update.message.reply_text(reason)
        return
    log_message(f"Owner started a {kind} of {action_id} to {to}", details['ourAddress'])
    await update.message.reply_text(f"{kind.capitalize()} of {action_id} started. You'll get a message if it fails, see /tradeinfo {action_id} for the result.")

@owner_only
async def release(update: Update, context: CallbackContext, bot_state: GlobalState) -> None:
    parsed = await read_args(update, context, bot_state, "/release <trade_id>\nPays the seller, also used to retry a failed release")
    if not parsed:
        return
    action_id, details, _, confirmed = parsed
    to = details.get('sellerAddress')
    if not to and details.get('item_id'):
        to = (bot_state.get_item_details(details['item_id']) or {}).get('sellerAddress')
    await pay(update, context, bot_state, 'release', action_id, details, to, confirmed, f"/release {action_id}")

@owner_only
async def refund(update: Update, context: CallbackContext, bot_state: GlobalState) -> None:
    usage = "/refund <trade_id> <buyer's address>\nSends everything in the escrow wallet to that address"
    parsed = await read_args(update, context, bot_state, usage)
    if not parsed:
        return
    action_id, details, rest, confirmed = parsed
    if len(rest) != 1:
        await update.message.reply_text(f"Usage: {usage}")
        return
    if not can_pay_to(rest[0], details['currency']):
        await update.message.reply_text(f"That's not an address we can send {details['currency']} to")
        return
    await pay(update, context, bot_state, 'refund', action_id, details, rest[0], confirmed, f"/refund {action_id} {rest[0]}")

@owner_only
async def closetrade(update: Update, context: CallbackContext, bot_state: GlobalState) -> None:
    parsed = await read_args(update, context, bot_state, "/closetrade <trade_id>\nCloses a trade and frees both people. Moves no money")
    if not parsed:
        return
    action_id, details, _, confirmed = parsed
    if action_id in payouts._active:
        await update.message.reply_text("A payout for this trade is running right now")
        return
    if details['status'].startswith('close') and details['status'] != 'close[delivered]':
        if details.get('needs_owner'):
            if not confirmed:
                await update.message.reply_text(
                    f"{action_id} is already closed: {details['status']}\nIn the escrow wallet: {await wallet_text(details)}\n\n"
                    f"To remove it from /stuck without moving money send:\n/closetrade {action_id} confirm"
                )
                return
            payouts.flag_for_owner(bot_state, action_id, '')
            await update.message.reply_text(f"{action_id} is no longer listed in /stuck")
            return
        await update.message.reply_text(f"Already closed: {details['status']}")
        return
    if not confirmed:
        await update.message.reply_text(
            f"Close {action_id}?\n\nStatus: {details['status']}\nIn the escrow wallet: {await wallet_text(details)}\n\n"
            f"No money is moved. If the wallet isn't empty you probably want /release or /refund, both also work later.\nTo go ahead send:\n/closetrade {action_id} confirm"
        )
        return
    was_open = details['status'].startswith('open')
    if payouts.is_trade_id(action_id):
        close_trade(bot_state, action_id, 'close[by owner]')
    else:
        for timer in ('payment_timeout', 'manual_timeout', 'product_confirmation_timeout'):
            if details.get(timer):
                bot_state.remove_timer(details[timer])
        if was_open and bot_state.get_item_details(details['item_id']):
            close_trade(bot_state, action_id, 'close[by owner]') # also frees the reserved stock
        else:
            details['status'] = 'close[by owner]'
            payouts.save(bot_state, action_id, details)
    payouts.flag_for_owner(bot_state, action_id, '')
    await update.message.reply_text(f"{action_id} is closed")
    if was_open:
        people = {details.get('buyer'), payouts.seller_of(bot_state, details), details.get('broker')}
        for person in filter(None, people):
            try:
                await context.bot.send_message(chat_id=person, text=f"{action_id} was closed by support.")
            except Exception as e:
                log_message(f"Couldn't message {person}: {e}", "error_log", True)

@owner_only
async def stuck(update: Update, context: CallbackContext, bot_state: GlobalState) -> None:
    ids = [i for i in bot_state.find_unfinished_payouts() if i not in payouts._active]
    if not ids:
        await update.message.reply_text("No alerts are waiting for you")
        return
    lines = []
    for action_id in ids[:30]:
        details = payouts.load(bot_state, action_id)
        last = details.get('payout') or {}
        if details.get('needs_owner'):
            state, reason = details['status'], details['needs_owner']
        else:
            state, reason = f"{last.get('kind', '')} {last.get('state', '')}", last.get('error', '')
        lines.append(f"{action_id} | {details['tradeAmount']} {details['currency']} | {state}\n{reason}".strip())
    more = f"\n\n...and {len(ids) - 30} more" if len(ids) > 30 else ""
    await update.message.reply_text(("Alerts waiting for you:\n\n" + "\n\n".join(lines) + more)[:4000] + "\n\nUse /tradeinfo <id> for details")

commands = [
    {'function': release, 'aliases': ['/release', '/retrytx']},
    {'function': refund, 'aliases': ['/refund']},
    {'function': closetrade, 'aliases': ['/closetrade']},
    {'function': stuck, 'aliases': ['/stuck']},
]
