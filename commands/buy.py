import time
from decimal import Decimal
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import CallbackContext
import random

from globalState import GlobalState
from imports.utils import calc_fee, fee_rate, log_message, md
from imports.wallet_utils import generateWallet
from imports.async_bridge import call_bot
from imports.payouts import tell
from commands.cancel import close_trade
from transaction_checker_at_interval import alert_stuck_money

PAYMENT_TIME = 10*60 # seconds
OPTIONS = {'option_16', 'option_17'}

def invoice_buttons(tx_id, can_confirm):
    rows = [[InlineKeyboardButton("Refresh Time", callback_data=f'option_16|{tx_id}')]]
    if can_confirm:
        rows.append([InlineKeyboardButton("I have Sent", callback_data=f'option_17|{tx_id}')])
    return InlineKeyboardMarkup(rows)

def invoice(tx_id, tx_details, item_details, time_text, status, pay=True):
    amount = f"`{tx_details['tradeAmount']}` *{tx_details['currency']}*"
    text = (
        f"━━━━⍟𝗘𝘀𝗰𝗿𝗼𝘄 𝗦𝗵𝗶𝗲𝗹𝗱⍟━━━━\n𝗧𝘅 𝗜𝗗: `{tx_id}`\n𝗜𝘁𝗲𝗺: {md(item_details['title'])}\n𝗦𝗲𝗹𝗹𝗲𝗿: @{md(tx_details['seller_username'])}\n"
        f"𝗡𝗲𝘁 𝗖𝗵𝗮𝗿𝗴𝗲𝘀: {amount}\n𝗘𝘀𝗰𝗿𝗼𝘄 𝗙𝗲𝗲:{tx_details['fee']} ({Decimal(tx_details['fee_percentage'])*100:f}%)\n"
        f"𝗗𝗲𝗹𝗶𝘃𝗲𝗿𝘆 𝗠𝗼𝗱𝗲: {item_details['type']}\n𝗧𝗶𝗺𝗲 𝗥𝗲𝗺𝗮𝗶𝗻𝗶𝗻𝗴: {time_text}\n𝗜𝗻𝘃𝗼𝗶𝗰𝗲 𝗦𝘁𝗮𝘁𝘂𝘀: {status}\n"
    )
    if pay:
        text += f"\nSend only {amount} to address below\n`{tx_details['ourAddress']}` \n\n *NOTE:* If sending from an Exchange, be sure to withdraw this amount *plus Exchange's fee*"
    return text

async def execute(update: Update, context: CallbackContext, bot_state: GlobalState) -> None:
    if not context.args:
        await update.message.reply_text("Enter a item ID")
        return
    item_id = context.args[0]
    item_details = bot_state.get_item_details(item_id)
    if not item_details:
        await update.message.reply_text("Invalid Item ID")
        return
    # Old items can have a price of 0 or less, which would count as paid right away
    if item_details['toggle'] == 'disabled' or (item_details['stock']-item_details['lockedStock']) <=0 or Decimal(item_details['price']) <= 0:
        await update.message.reply_text("Item is unavaliable for purchase at the moment")
        return

    buyer = update.message.from_user
    seller_chat = await context.bot.get_chat(item_details['seller'])
    fee_percentage = fee_rate(bot_state.config, item_details['currency'])
    fee = calc_fee(item_details['price'], fee_percentage, item_details['currency'], True)
    tx_id = "TXID"+''.join([str(random.randint(0, 9)) for _ in range(12)])
    tx_details = {
        "buyer": str(buyer.id),
        "buyer_username": buyer.username if buyer.username else buyer.full_name,
        "seller": item_details['seller'],
        "seller_username": seller_chat.username if seller_chat.username else seller_chat.full_name,
        "sellerAddress": item_details['sellerAddress'],
        "item_id": item_id,
        "timestamp": int(time.time()),
        "currency": item_details['currency'], #In case i add a functionality for an item to change currency later
        "itemAmount": 1,
        "tradeAmount": str(Decimal(item_details['price']) + fee),
        "fee": str(fee),
        "fee_percentage" : str(fee_percentage),
        "brokerTrade": False,
        "broker_fee": 0,
        "brokerAddress": "",
        "ourAddress": '',
        "openUpto": int(time.time()) + PAYMENT_TIME,
        "status": "open",
        "lastRefresh": int(time.time()),
        "message_id": '',
        "payment_timeout": ''
    }
    bot_state.set_tx_var(tx_id, tx_details)
    try:
        tx_details['ourAddress'] = generateWallet(tx_id, bot_state)
        if not tx_details['ourAddress']:
            raise ValueError(f"No wallet for {tx_details['currency']}")
        message = await update.message.reply_text(
            invoice(tx_id, tx_details, item_details, f"{PAYMENT_TIME//60}min", "Open"),
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=invoice_buttons(tx_id, True)
        )
    except Exception as e:
        # Nothing is reserved yet, so there is nothing to undo
        log_message(f"Invoice {tx_id} failed: {e}", "error_log", True)
        tx_details['status'] = 'close[invoice_failed]'
        bot_state.set_tx_var(tx_id, tx_details)
        await update.message.reply_text("An error has occurred, please try again later")
        return

    # The buyer can pay now, so reserve the stock
    tx_details['message_id'] = message.message_id
    tx_details['payment_timeout'] = bot_state.add_timeout(PAYMENT_TIME, tx_id, 'commands.buy')
    bot_state.set_tx_var(tx_id, tx_details)
    bot_state.add_address_to_check_queue(tx_details['ourAddress'], tx_id, tx_details['currency']) # not everyone taps "I have Sent"
    item_details['lockedStock'] += 1
    bot_state.add_item(item_id, item_details)

async def button(update: Update, context: CallbackContext, bot_state: GlobalState, tx_id: str, option: str) -> None:
    query = update.callback_query
    tx_details = bot_state.get_tx_var(tx_id)
    if not tx_details or tx_details['buyer'] != str(query.from_user.id) or tx_details['status'] not in ['open', 'open[awaiting_payment]']:
        return
    item_details = bot_state.get_item_details(tx_details['item_id'])
    time_left = max(0, int(tx_details['openUpto']) - int(time.time()))
    minutes, seconds = divmod(time_left, 60)
    if seconds == 0:
        time_text = f"{minutes} min"
    elif minutes == 0:
        time_text = f"{seconds} sec"
    else:
        time_text = f"{minutes} min {seconds} sec"

    if option == 'option_16':
        wait = 30 - (int(time.time()) - int(tx_details['lastRefresh']))
        if wait > 0:
            await query.answer(text=f"Try to refresh time after {wait}sec", show_alert=True)
            return
        tx_details['lastRefresh'] = int(time.time())
        bot_state.set_tx_var(tx_id, tx_details)
    elif option == 'option_17' and tx_details['status'] == 'open':
        with bot_state.lock(tx_id): # the payment may be noticed at this very moment
            if tx_details['status'] != 'open':
                return
            bot_state.add_address_to_check_queue(tx_details["ourAddress"], tx_id,  tx_details["currency"], claimed=True)
            tx_details['status'] = 'open[awaiting_payment]'
            bot_state.set_tx_var(tx_id, tx_details)
        await context.bot.send_message(chat_id=tx_details['buyer'], text="━━━━⍟𝗘𝘀𝗰𝗿𝗼𝘄 𝗦𝗵𝗶𝗲𝗹𝗱⍟━━━━\nAlrighty Right! We will check your payment status every minute now until we receive it, once confirmed in Blockchain, we will proceed.")

    is_open = tx_details['status'] == 'open'
    status = "Open" if is_open else "Awaiting Blockchain Confirmation"
    try:
        await query.edit_message_text(
            invoice(tx_id, tx_details, item_details, time_text, status),
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=invoice_buttons(tx_id, is_open)
        )
    except TelegramError as e:
        log_message(f"Couldn't update invoice {tx_id}: {e}", "error_log", True)

def timeout_up(context, bot, bot_state: GlobalState):
    with bot_state.lock(context): # the payment may be noticed at this very moment
        tx_details = bot_state.get_tx_var(context)
        if not tx_details or tx_details['status'] not in ["open", "open[awaiting_payment]"]:
            return
        close_trade(bot_state, context, 'close[payment_timeout]')
    item_details = bot_state.get_item_details(tx_details['item_id']) or {'title': '(removed item)', 'type': '-'}
    if tx_details.get('received'):
        tell(bot, tx_details['buyer'], f"{context} was closed because the rest of the payment did not arrive in time. We still hold the {tx_details['received']} {tx_details['currency']} you sent, use /contact and mention {context} to get it back")
        alert_stuck_money(bot_state, bot, context, f"Buyer paid only {tx_details['received']} of {tx_details['tradeAmount']} {tx_details['currency']}")
    try:
        call_bot(bot.edit_message_text(
            text=invoice(context, tx_details, item_details, "Time Out!", "Invoice Expired", pay=False),
            chat_id=tx_details['buyer'],
            message_id=tx_details['message_id'],
            parse_mode=ParseMode.MARKDOWN,
        ), timeout=30)
    except Exception as e:
        log_message(f"Couldn't update invoice {context}: {e}", "error_log", True)

description = "Buy an item from Shop"
aliases = ['/buy']
enabled = False
hidden = True
OperaterCommand = False
