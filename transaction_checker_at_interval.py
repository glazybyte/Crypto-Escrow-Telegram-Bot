import asyncio, time, traceback
from concurrent.futures import ThreadPoolExecutor
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode
from telegram.ext import CallbackContext
from imports.ltc_transaction_checker import ltcTransactionChecker
from imports.solwalletbalance import get_finalized_sol_balance, USDT_MINT_ADDRESS
from imports.bsc_wallet_balance import get_finalized_bsc_balance, USDT_CONTRACT_ADDRESS
from imports.doge_transaction_checker import dogeTransactionChecker
from decimal import Decimal

from imports.utils import log_message, md, send
from imports.async_bridge import call_bot
from commands.escrow import close_trade
from globalState import GlobalState
from imports.payouts import TRADE_REMINDER, TRADE_TIME, alert_stuck_money, load, save, seller_of, set_step_timer, start_payout, tell

WATCH_TIME = 24*60*60 # seconds. An unpaid trade is closed after this, then its wallet is watched this long once more
CLAIM_TIME = 2*60*60 # how long a wallet is checked more often after the buyer tapped "I have Sent"
TOP_UP_TIME = 30*60 # extra time for a shop order to send the missing part
BLOCKCYPHER = ('LTC', 'DOGE')
BLOCKCYPHER_GAP = 2*60 # at most 720 requests a day. Its free plan allows 1000, payouts and /cancel need the others

_last_check = {}
_last_blockcypher = 0

def check_wallet(address, currency):
    if currency == 'LTC':
        return ltcTransactionChecker(address)
    if currency == 'DOGE':
        return dogeTransactionChecker(address)
    if currency in ('SOL (Solana)', 'USDT (Solana)'):
        return get_finalized_sol_balance(address, USDT_MINT_ADDRESS if currency == 'USDT (Solana)' else None)
    if currency in ('BNB (BSC Bep-20)', 'USDT (BSC Bep-20)'):
        return get_finalized_bsc_balance(address, USDT_CONTRACT_ADDRESS if currency == 'USDT (BSC Bep-20)' else None)
    raise ValueError(f"Unknown currency: {currency}")

def pick_wallets(queue, now):
    """The wallets to check in this round. Those whose buyer says to have paid come around more often."""
    global _last_blockcypher
    for address in set(_last_check) - set(queue):
        del _last_check[address]
    picked, blockcypher = [], []
    for address, entry in queue.items():
        claimed = entry.get('claimed') and now - entry['__time_added'] < CLAIM_TIME
        waited = now - _last_check.get(address, 0)
        if entry['currency'] in BLOCKCYPHER:
            interval = BLOCKCYPHER_GAP if claimed else 10*60
            if waited >= interval:
                blockcypher.append((waited / interval, address))
        elif claimed or waited >= 60:
            picked.append(address)
    if blockcypher and now - _last_blockcypher >= BLOCKCYPHER_GAP:
        picked.append(max(blockcypher)[1])
        _last_blockcypher = now
    for address in picked:
        _last_check[address] = now
    return picked

def execute(bot_state: GlobalState, bot):
    log_file = 'Transaction_checker_at_Interval'
    while True:
        with ThreadPoolExecutor() as executor:
            try:
                queue = bot_state.get_all_queue_addresses()
                futures = [executor.submit(check_wallet, address, queue[address]['currency']) for address in pick_wallets(queue, time.time())]
                handle_results(futures, bot_state, bot, log_file)
            except Exception as e:
                error_message = f"An error occurred: {str(e)}\n"
                error_message += ''.join(traceback.format_exception(None, e, e.__traceback__))

                # Log the detailed error message
                log_message(error_message, log_file, True)

        time.sleep(20)

def handle_results(futures, bot_state: GlobalState, bot, log_file):
    """One failing wallet must not stop the others from being processed."""
    for future in futures:
        try:
            handleResponse(future.result(), bot_state, bot)
        except Exception as e:
            error_message = f"An error occurred: {str(e)}\n"
            error_message += ''.join(traceback.format_exception(None, e, e.__traceback__))
            log_message(error_message, log_file, True)

def handleResponse(response, bot_state: GlobalState, bot):
    """Compares everything a wallet has received so far with what the trade needs.
    'amount' is confirmed money, 'pending' is on its way (only known for LTC and DOGE)."""
    result, link = response
    address = result['publicKey']
    if result.get('code') == 'error':
        log_message(f"Error: {result['message']}", address)
        return
    entry = bot_state.get_address_info(address)
    if not entry:
        return # a payout or refund started meanwhile
    tradeId = entry['tradeId']
    details = load(bot_state, tradeId)
    if not details:
        log_message(f"Wallet belongs to unknown trade {tradeId}, not watched anymore", address)
        bot_state.remove_address_from_queue(address)
        return
    amount, pending = Decimal(str(result.get('amount', 0))), Decimal(str(result.get('pending', 0)))
    needed, received = Decimal(details['tradeAmount']), Decimal(details.get('received', 0))
    status = details['status']
    waiting = status in ('open', 'open[awaiting_payment]')
    if not waiting and not status.startswith('close'):
        bot_state.remove_address_from_queue(address) # already paid
        return

    if amount >= needed and (waiting or is_late_order(tradeId, status)):
        log_message(f"[Wallet Checker]:: {amount} {details['currency']} received for {tradeId}", address)
        proceed_transaction(bot_state, tradeId, entry, details, bot, link)
        return
    if amount > received:
        if not waiting:
            paid_after_close(bot_state, bot, tradeId, amount)
        elif not pending: # otherwise the rest may already be on its way
            ask_for_rest(bot_state, bot, tradeId, entry, amount, needed)

    # Only reached after a successful check, so a wallet is never given up without a last look
    if not pending and time.time() - entry['__time_added'] >= WATCH_TIME:
        if waiting:
            expire(bot_state, bot, tradeId, amount)
        else:
            bot_state.remove_address_from_queue(address)

def is_late_order(tradeId, status):
    """A shop order that is paid a bit too late is still delivered. Anything else that is closed stays closed."""
    return tradeId.startswith('TXID') and status == 'close[payment_timeout]'

def ask_for_rest(bot_state, bot, tradeId, entry, amount, needed):
    is_order = tradeId.startswith('TXID')
    with bot_state.lock(tradeId):
        details = load(bot_state, tradeId)
        if details['status'] not in ('open', 'open[awaiting_payment]'):
            return
        # Only the first part gives more time, or many tiny parts could hold the seller forever
        first = not details.get('received')
        details['received'] = str(amount)
        if is_order:
            if first:
                bot_state.remove_timer(details['payment_timeout'])
                details['openUpto'] = int(time.time()) + TOP_UP_TIME
                details['payment_timeout'] = bot_state.add_timeout(TOP_UP_TIME, tradeId, 'commands.buy')
            time_left = details['openUpto'] - time.time()
        else:
            if first:
                bot_state.add_address_to_check_queue(details['ourAddress'], tradeId, details['currency'], claimed=True)
            time_left = WATCH_TIME if first else entry['__time_added'] + WATCH_TIME - time.time()
        save(bot_state, tradeId, details)
    currency, minutes = details['currency'], max(1, round(time_left / 60))
    tell(bot, details['buyer'],
        f"We received {amount:f} {currency} for {tradeId}, but {needed:f} {currency} is needed.\n\n"
        f"Please send the missing `{needed - amount:f}` {currency} to the same wallet within {f'{minutes // 60} hours' if minutes >= 120 else f'{minutes} minutes'}:\n`{details['ourAddress']}`\n\n"
        f"Exchanges often take their fee out of the amount, so add it on top. If you can't send the rest, use /contact and mention {tradeId}",
        parse_mode=ParseMode.MARKDOWN)
    if not is_order:
        text = f"The buyer has sent only a part of the payment for {tradeId} ({amount:f} of {needed:f} {currency}). We asked for the rest. Do NOT deliver yet"
        tell(bot, details['seller'], text)
        tell(bot, details.get('broker'), text)

def paid_after_close(bot_state, bot, tradeId, amount):
    with bot_state.lock(tradeId):
        details = load(bot_state, tradeId)
        details['received'] = str(amount)
        save(bot_state, tradeId, details)
    log_message(f"Payment arrived for closed trade {tradeId} ({details['status']}), needs a manual refund", details['ourAddress'])
    tell(bot, details["buyer"], f"We received your payment for {tradeId}, but this trade was already canceled. Your funds are in our escrow wallet, use /contact and mention the trade ID to get them back")
    alert_stuck_money(bot_state, bot, tradeId, "Payment arrived after the trade was closed")

def expire(bot_state, bot, tradeId, amount):
    with bot_state.lock(tradeId):
        details = load(bot_state, tradeId)
        if details['status'] not in ('open', 'open[awaiting_payment]'):
            return
        close_trade(bot_state, tradeId, 'close[insuff_funds_receieved]' if amount else 'close[payment_expired]')
        # It may still arrive, keep looking for another day
        bot_state.add_address_to_check_queue(details['ourAddress'], tradeId, details['currency'])
    tell(bot, details['buyer'], f"{tradeId} was closed because the full payment did not arrive in time. Do NOT send any more for it" + (f"\n\nWe still hold the {amount:f} {details['currency']} you sent, use /contact and mention the trade ID to get it back" if amount else ''))
    for person in (seller_of(bot_state, details), details.get('broker')):
        tell(bot, person, f"{tradeId} was closed because the buyer did not pay the full amount in time")
    if amount:
        alert_stuck_money(bot_state, bot, tradeId, f"Buyer paid only {amount:f} of {details['tradeAmount']} {details['currency']}")

def order_text(bot_state, tx_id, tx_details, body):
    item_details = bot_state.get_item_details(tx_details['item_id']) or {'title': '(removed item)'}
    return f"━━━━⍟𝗘𝘀𝗰𝗿𝗼𝘄 𝗦𝗵𝗶𝗲𝗹𝗱⍟━━━━\n𝗧𝘅 𝗜𝗗: `{tx_id}`\n𝗜𝘁𝗲𝗺: {md(item_details['title'])}\n𝗡𝗲𝘁 𝗖𝗵𝗮𝗿𝗴𝗲𝘀: {tx_details['tradeAmount']} *{tx_details['currency']}*\n{body}"

def order_buttons(tx_id, *rows):
    return InlineKeyboardMarkup([[InlineKeyboardButton(text, callback_data=f"{option}|{tx_id}")] for text, option in rows])

# How long people have for each step of a paid order, in seconds
TAKE_REMINDER = 60*60 # the buyer hasn't tapped "Take Delivery" yet
TAKE_TIME = 24*60*60 # after this we send the keys anyway
CONFIRM_TIME = 10*60 # the buyer took the keys just now and says if they work
CONFIRM_TIME_MANUAL = 24*60*60 # the seller delivered by hand, the buyer may be asleep. Reminded halfway
CONFIRM_TIME_AWAY = 24*60*60 # same, but the keys were sent without the buyer asking for them
ISSUE_TIME = 24*60*60 # the seller solves a problem, then the owner decides

CONFIRM_ROWS = (("Confirm Working", 'option_18'), ("I am Having Issues", 'option_19'))

def proceed_transaction(bot_state: GlobalState, tradeId, wallet, tradeDetails, bot, arg):
    """The payment has arrived. The trade is saved before anyone is told, and a user who can't be reached changes nothing."""
    with bot_state.lock(tradeId): # the buyer may tap a button or cancel at this very moment
        tradeDetails = load(bot_state, tradeId)
        status = tradeDetails['status']
        late_order = is_late_order(tradeId, status)
        accepted = status in ('open', 'open[awaiting_payment]') or late_order
        if accepted:
            tradeDetails['status'] = 'open[paid]'
            tradeDetails['needs_owner'] = ''
            if tradeId.startswith('TRADE'):
                tradeDetails['step8'] = 'done' # also when the buyer never tapped "I have Sent"
                tradeDetails['reminded'] = False
                set_step_timer(bot_state, tradeId, tradeDetails, TRADE_REMINDER)
            save(bot_state, tradeId, tradeDetails)
            bot_state.remove_address_from_queue(tradeDetails['ourAddress'])
    if not accepted:
        if status.startswith('close'):
            paid_after_close(bot_state, bot, tradeId, Decimal(tradeDetails['tradeAmount']))
        return

    if tradeId.startswith('TRADE'):
        text = f"Buyer has sent the payment to our escrow wallet, You can now safely deliever your product \n\n It's recomended that you keep delievery and working proof to yourself until you receive the payment. \n\n CLick button below after you have delivered it \n"
        if tradeDetails["currency"] in ["LTC", "DOGE"]:
            text += f'TX: {arg}'
        else:
            text += f'Escrow Wallet: {arg}'
        if tell(bot, tradeDetails["seller"], text, reply_markup=order_buttons(tradeId, ("I have Sent", 'option_9'))):
            tell(bot, tradeDetails["buyer"], "Your Transaction is now confirmed in Blockchain, seller is now notified to send your product")
        else:
            tell(bot, tradeDetails["buyer"], f"Your Transaction is now confirmed in Blockchain, but we can't reach the seller. Support has been notified, you can also use /contact and mention {tradeId}")
            alert_stuck_money(bot_state, bot, tradeId, "Paid, but the seller can't be reached")
        return

    item_details = bot_state.get_item_details(tradeDetails["item_id"])
    bot_state.remove_timer(tradeDetails['payment_timeout'])
    if not item_details or (item_details['type'] == 'automatic' and not item_details['stockList']):
        bot_state.set_tx_var(tradeId, tradeDetails)
        tell(bot, tradeDetails["buyer"], f"We received your payment for {tradeId}, but the item is not available anymore. Support has been notified, you can also use /contact")
        alert_stuck_money(bot_state, bot, tradeId, "Paid, but there is nothing left to deliver")
        return
    if late_order:
        item_details['lockedStock'] += 1 # was given back when the invoice expired

    automatic = item_details['type'] == 'automatic'
    if automatic:
        tradeDetails['delivery'] = item_details['stockList'].pop()
        tradeDetails['taken'] = False
        set_step_timer(bot_state, tradeId, tradeDetails, TAKE_REMINDER)
        close_trade(bot_state, tradeId, 'close[delivered]') # also saves the item
    else:
        tradeDetails['manual_timeout'] = bot_state.add_timeout(24*60*60, tradeId)
        bot_state.set_tx_var(tradeId, tradeDetails)
        bot_state.add_item(tradeDetails["item_id"], item_details)

    paid_invoice = order_text(bot_state, tradeId, tradeDetails, f"𝗦𝗲𝗹𝗹𝗲𝗿: @{md(tradeDetails['seller_username'])}\n𝗗𝗲𝗹𝗶𝘃𝗲𝗿𝘆 𝗠𝗼𝗱𝗲: {item_details['type']}\n𝗜𝗻𝘃𝗼𝗶𝗰𝗲 𝗦𝘁𝗮𝘁𝘂𝘀: Paid\n")
    try:
        call_bot(bot.edit_message_text(
            parse_mode=ParseMode.MARKDOWN,
            text=paid_invoice,
            chat_id=tradeDetails["buyer"],
            message_id=tradeDetails["message_id"]
        ), timeout=30)
    except Exception as e:
        log_message(f"Couldn't update the invoice: {e}", wallet['publicKey'] if 'publicKey' in wallet else tradeId)
        tell(bot, tradeDetails["buyer"], paid_invoice, parse_mode=ParseMode.MARKDOWN)

    if automatic:
        reached = tell(bot, tradeDetails["buyer"],
            order_text(bot_state, tradeId, tradeDetails, "*Item Delivery*\nWe recommend to start recording a video while clicking 'Take Delivery' and verifying your keys for proof\n\nIf you don't click it, we send the product here in 24 hours"),
            parse_mode=ParseMode.MARKDOWN, reply_markup=order_buttons(tradeId, ("Take Delivery", 'option_23')))
        if not reached:
            alert_stuck_money(bot_state, bot, tradeId, f"Paid, but the buyer can't be reached to take the delivery (/release {tradeId} pays the seller)")
    else:
        tell(bot, tradeDetails["buyer"],
            order_text(bot_state, tradeId, tradeDetails, "Seller is notified to Deliver your Product.\n(if seller fails to deliver within 1 day or you have issues contact us)"),
            parse_mode=ParseMode.MARKDOWN)
        reached = tell(bot, item_details["seller"],
            order_text(bot_state, tradeId, tradeDetails, f"𝗕𝘂𝘆𝗲𝗿: @{md(tradeDetails['buyer_username'])} ({tradeDetails['buyer']})\n\nThe Buyer has paid the amount, do the delivery!"),
            parse_mode=ParseMode.MARKDOWN, reply_markup=order_buttons(tradeId, ("I have Sent", 'option_20')))
        if not reached:
            alert_stuck_money(bot_state, bot, tradeId, "Paid, but the seller can't be reached")

def release_payment(bot_state, bot, tx_id):
    """Pays the seller in the background, who hears about it once it is sent. False if that isn't possible.
    Like alert_stuck_money only for background threads."""
    reason = start_payout(bot_state, bot, tx_id)
    if reason:
        log_message(f"Payout of {tx_id} not started: {reason}", "error_log", True)
        if load(bot_state, tx_id)['status'] in ('open[paid]', 'close[delivered]'): # otherwise it was already started
            alert_stuck_money(bot_state, bot, tx_id, f"The seller could not be paid: {reason}")
            return False
    return True

def trade_timeout(bot_state, bot, tradeId):
    """A paid /escrow trade doesn't move on. First a reminder for the one who has to act, later the owner decides.
    These trades can be about anything, so nobody is paid or refunded automatically."""
    with bot_state.lock(tradeId): # they may tap the button at this very moment
        details = load(bot_state, tradeId)
        if not details or details['status'] != 'open[paid]' or details['step10'] == 'done':
            return
        remind = not details.get('reminded') and not details.get('disputed')
        if remind:
            details['reminded'] = True
            set_step_timer(bot_state, tradeId, details, TRADE_TIME - TRADE_REMINDER)
    delivered = details['step9'] == 'done'
    days = (TRADE_TIME - TRADE_REMINDER) // (24*60*60)
    if remind and delivered:
        tell(bot, details['buyer'], f"Reminder: the seller of {tradeId} says your product was sent.\n\nIf it works, click the button below and we pay the seller. If something is wrong, click 'I have a Problem' instead.\n\nWithout an answer, support looks at the trade in {days} days",
            reply_markup=order_buttons(tradeId, ("I Confirm", 'option_10'), ("I have a Problem", 'option_26')))
    elif remind:
        tell(bot, details['seller'], f"Reminder: {tradeId} is paid and the buyer is waiting for your product.\n\nClick the button below after you have delivered it. If you need more time, tell the buyer.\n\nWithout an answer, support looks at the trade in {days} days",
            reply_markup=order_buttons(tradeId, ("I have Sent", 'option_9')))
    else:
        happened = "hasn't moved for 3 days"
        if details.get('disputed'):
            reason = "The buyer reported a problem and it wasn't solved within 1 day"
            happened = "has a problem that wasn't solved within 1 day"
        elif delivered:
            reason = "The buyer didn't confirm the delivery within 3 days"
        elif details.get('buyer_unreachable'):
            reason = "The seller says it is delivered, but the buyer can't be reached to confirm it"
        else:
            reason = "The seller hasn't delivered within 3 days after the payment"
        alert_stuck_money(bot_state, bot, tradeId, f"{reason}. Decide who gets the money (/release {tradeId} pays the seller)")
        for person in (details['buyer'], details['seller'], details.get('broker')):
            tell(bot, person, f"{tradeId} {happened}, so support has been notified. You can still finish the trade, or use /contact to tell your side")

def timeout_up(context, bot, bot_state: GlobalState):
    if context.startswith('TRADE'):
        trade_timeout(bot_state, bot, context)
        return
    if not context.startswith('TXID'):
        return
    tx_details = bot_state.get_tx_var(context)
    if not tx_details or tx_details['status'] not in ['open[paid]', 'close[delivered]']:
        return # already paid, refunded or closed by the owner
    def text(body):
        return order_text(bot_state, context, tx_details, body)
    buyer, seller = tx_details['buyer'], seller_of(bot_state, tx_details)

    if tx_details.get('issue'):
        alert_stuck_money(bot_state, bot, context, f"The buyer reported an issue and it wasn't resolved within 1 day. Decide who gets the money (/release {context} pays the seller)")
        for person in (buyer, seller):
            tell(bot, person, text("\nThe issue wasn't resolved within 1 day, so support has been notified and will decide. Use /contact to tell your side"), parse_mode=ParseMode.MARKDOWN)

    elif tx_details.get('taken') is False: # orders from older versions don't have it, their timer means the keys were taken
        if not tx_details.get('reminded'):
            tx_details['reminded'] = True
            set_step_timer(bot_state, context, tx_details, TAKE_TIME - TAKE_REMINDER)
            tell(bot, buyer, text("*Your product is waiting for you*\nClick 'Take Delivery' to get it. If you don't, we send it here in 23 hours"),
                parse_mode=ParseMode.MARKDOWN, reply_markup=order_buttons(context, ("Take Delivery", 'option_23')))
        else:
            deliver_anyway(bot_state, bot, context)

    elif tx_details.get('sellerStatus') == 'delivered' and tx_details.get('confirm_reminded') is False: # older orders don't have it
        tx_details['confirm_reminded'] = True
        set_step_timer(bot_state, context, tx_details, CONFIRM_TIME_MANUAL // 2)
        tell(bot, buyer, text("\nReminder: the seller says to have delivered the product(s). Does it work? Without an answer, the seller is paid in 12 hours"),
            parse_mode=ParseMode.MARKDOWN, reply_markup=order_buttons(context, *CONFIRM_ROWS))

    elif 'delivery' in tx_details or tx_details.get('sellerStatus') == 'delivered':
        with bot_state.lock(context): # the buyer may report an issue at this very moment
            if tx_details.get('issue'):
                return
            tx_details['time_over'] = True
            bot_state.set_tx_var(context, tx_details)
        if release_payment(bot_state, bot, context):
            tell(bot, buyer, text("\n You Failed to provide a response, releasing payment to Seller"), parse_mode=ParseMode.MARKDOWN)

    elif tx_details.get('buyer_unreachable'):
        # The seller did their part, so this is not their fault and /release must stay possible
        alert_stuck_money(bot_state, bot, context, f"The seller says it is delivered, but the buyer can't be reached to confirm it (/release {context} pays the seller)")
        tell(bot, seller, text("\nWe still can't reach the buyer, so support has been notified and will decide. Keep your proof of delivery"), parse_mode=ParseMode.MARKDOWN)

    else:
        close_trade(bot_state, context, 'close[manual_delivery_timeout]')
        alert_stuck_money(bot_state, bot, context, "Seller did not deliver within 1 day")
        tell(bot, seller, text("\n You Failed to deliver goods within 1 day, transaction has been marked Canceled!"), parse_mode=ParseMode.MARKDOWN)
        tell(bot, buyer, text("\n Seller failed to provide you a solution it seems, you can collect your funds by contacting us. Use /contact"), parse_mode=ParseMode.MARKDOWN)

def delivery_text(bot_state, tx_id, tx_details, time_text):
    return order_text(bot_state, tx_id, tx_details, f"Delivery Key(s):\n {md(tx_details['delivery'])}\n(you have {time_text} to confirm if working or not)")

def deliver_anyway(bot_state, bot, tx_id):
    """The buyer never took the delivery. The seller is only paid after the keys have reached the buyer."""
    with bot_state.lock(tx_id): # the buyer may take it at this very moment
        tx_details = bot_state.get_tx_var(tx_id)
        if tx_details.get('taken'):
            return
        tx_details['taken'] = True
        set_step_timer(bot_state, tx_id, tx_details, CONFIRM_TIME_AWAY)
    if tell(bot, tx_details['buyer'], delivery_text(bot_state, tx_id, tx_details, '24 hours'), parse_mode=ParseMode.MARKDOWN, reply_markup=order_buttons(tx_id, *CONFIRM_ROWS)):
        tx_details['needs_owner'] = ''
        bot_state.set_tx_var(tx_id, tx_details)
        return
    bot_state.remove_timer(tx_details['product_confirmation_timeout'])
    tx_details['taken'] = False
    bot_state.set_tx_var(tx_id, tx_details)
    alert_stuck_money(bot_state, bot, tx_id, f"The buyer didn't take the delivery within 1 day and can't be reached (/release {tx_id} pays the seller)")

async def button(update: Update, context: CallbackContext, bot_state: GlobalState, tx_id: str, option: str):
    query = update.callback_query
    bot = context.bot
    user_id = str(query.from_user.id)
    tx_details = bot_state.get_tx_var(tx_id)
    if not tx_details or tx_details['status'] not in ['open[paid]', 'close[delivered]']:
        await query.answer(text="This order is not active anymore", show_alert=True)
        return
    seller = seller_of(bot_state, tx_details)
    buyer = tx_details['buyer']
    def text(body):
        return order_text(bot_state, tx_id, tx_details, body)

    if option == 'option_20':
        if user_id != seller or tx_details.get('sellerStatus') == 'delivered' or 'delivery' in tx_details:
            return # a modified Telegram app can send this for automatic orders too
        message = await send(bot, buyer,
            text(" Seller says to have delivered the product(s), click the button below to confirm (you have 24 hours to confirm if working or not, without an answer the seller is paid)"),
            parse_mode=ParseMode.MARKDOWN, reply_markup=order_buttons(tx_id, *CONFIRM_ROWS))
        if not message:
            tx_details['buyer_unreachable'] = True
            bot_state.set_tx_var(tx_id, tx_details)
            await send(bot, seller, f"We couldn't reach the buyer. Keep your proof of delivery, try the button again later, or use /contact and mention {tx_id}")
            return
        bot_state.remove_timer(tx_details.get('manual_timeout'))
        tx_details.update(sellerStatus='delivered', needs_owner='', confirm_reminded=False)
        set_step_timer(bot_state, tx_id, tx_details, CONFIRM_TIME_MANUAL // 2)
        close_trade(bot_state, tx_id, 'close[delivered]')
        await send(bot, seller, text(f"\n𝗕𝘂𝘆𝗲𝗿: @{md(tx_details['buyer_username'])}\n\n Asking Buyer for Confirmation, they have 24 hours"), parse_mode=ParseMode.MARKDOWN)
        return

    if user_id != buyer:
        return
    if option == 'option_23':
        if tx_details.get('taken') or 'delivery' not in tx_details:
            return
        await query.edit_message_text(delivery_text(bot_state, tx_id, tx_details, '10 minutes'),
            parse_mode=ParseMode.MARKDOWN, reply_markup=order_buttons(tx_id, *CONFIRM_ROWS))
        with bot_state.lock(tx_id):
            if tx_details.get('taken'):
                return # the 24 hours just ran out, the longer time counts
            tx_details.update(taken=True, needs_owner='')
            set_step_timer(bot_state, tx_id, tx_details, CONFIRM_TIME)

    elif option in ('option_18', 'option_21'):
        if not await asyncio.to_thread(release_payment, bot_state, bot, tx_id):
            await send(bot, buyer, f"Something went wrong. Support has been notified, you can also use /contact and mention {tx_id}")
            return
        await send(bot, buyer, text("Alrighty Right! Releasing payment to Seller, don't forget to share about our services."), parse_mode=ParseMode.MARKDOWN)

    elif option == 'option_19':
        with bot_state.lock(tx_id): # the time to confirm may run out at this very moment
            if tx_details.get('issue'):
                return
            too_late = tx_details.get('time_over')
            if not too_late:
                tx_details['issue'] = True
                set_step_timer(bot_state, tx_id, tx_details, ISSUE_TIME)
        if too_late:
            await query.answer(text="The time to confirm is over, use /contact", show_alert=True)
            return
        seller_told = await send(bot, seller,
            text(f"\n𝗕𝘂𝘆𝗲𝗿: @{md(tx_details['buyer_username'])}\n Buyer seems to be having Issues with the order, fix that by contacting them within 24 hours"), parse_mode=ParseMode.MARKDOWN)
        await send(bot, buyer,
            text(f"\n𝗦𝗲𝗹𝗹𝗲𝗿: @{md(tx_details['seller_username'])}\n\n Seller is notified to assist you, they have 1 day to resolve, then support decides\nClick button below if issue is resolved"),
            parse_mode=ParseMode.MARKDOWN, reply_markup=order_buttons(tx_id, ("Resolved", 'option_21')))
        if not seller_told:
            await asyncio.to_thread(alert_stuck_money, bot_state, bot, tx_id, "The buyer reported an issue and the seller can't be reached")
