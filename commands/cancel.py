from telegram import Update
from telegram.ext import CallbackContext
from telegram.error import TelegramError
import asyncio

from imports.utils import log_message

async def execute(update: Update, context: CallbackContext, bot_state) -> None:
    user_id = str(update.message.from_user.id)
    message_id = update.message.message_id
    tradeId = bot_state.getUserTrade(user_id)

    if tradeId == '':
        await update.message.reply_text(text=f"You have no ongoing Escrow", reply_to_message_id=message_id)
        return

    paid_text = f"This trade can't be canceled because the payment has already reached our escrow wallet.\nIf something went wrong use /contact and mention {tradeId}"
    tradeDetails = bot_state.get_var(tradeId)
    if not tradeDetails or tradeDetails['status'].startswith('close'):
        # Already closed but the user was never released from it
        bot_state.setUserTrade(user_id, '')
        bot_state.unlockUser(user_id)
        await update.message.reply_text(text=f"You have no ongoing Escrow", reply_to_message_id=message_id)
        return
    if tradeDetails['status'] != 'open':
        await update.message.reply_text(text=paid_text, reply_to_message_id=message_id)
        return

    if tradeDetails['ourAddress']:
        # The buyer may have paid without us noticing yet, so ask the blockchain first
        from imports.wallet_utils import escrow_wallet_has_funds # here to avoid a circular import
        try:
            has_funds = await asyncio.to_thread(escrow_wallet_has_funds, tradeDetails['ourAddress'], tradeDetails['currency'])
        except Exception as e:
            log_message(f"Cancel check failed for {tradeId}: {e}", tradeDetails['ourAddress'])
            await update.message.reply_text(text="We couldn't check the escrow wallet right now, so the trade was not canceled. Please try again in a minute.", reply_to_message_id=message_id)
            return
        if has_funds:
            await update.message.reply_text(text=paid_text, reply_to_message_id=message_id)
            return

    others = [
        party for party in {tradeDetails['seller'], tradeDetails['buyer'], tradeDetails['broker']}
        if party and party != user_id and bot_state.getUserTrade(party) == tradeId
    ]
    print(f'Canceling Escrow: {tradeId}')
    with bot_state.lock(tradeId):
        # The payment checker runs in another thread and may have updated the trade meanwhile
        changed = bot_state.get_var(tradeId)['status'] != 'open'
        if not changed:
            close_trade(bot_state, tradeId, "close[user_initiated]")
            if tradeDetails['ourAddress']:
                # A payment sent just before the cancel can still land, keep watching so it gets noticed
                bot_state.add_address_to_check_queue(tradeDetails['ourAddress'], tradeId, tradeDetails['currency'])
    if changed:
        await update.message.reply_text(text="The trade has just changed, so it was not canceled. Check your latest messages.", reply_to_message_id=message_id)
        return
    await update.message.reply_text(text=f"Aw well that's sad...\nHope to see you soon!!", reply_to_message_id=message_id)
    for party in others:
        text = f"Trade {tradeId} has been canceled by the other party."
        if party == tradeDetails['buyer']:
            text += "\nDo NOT send any payment for it."
        try:
            await context.bot.send_message(chat_id=party, text=text)
        except TelegramError as e:
            log_message(f"Couldn't tell {party} that {tradeId} was canceled: {e}", "error_log", True)

def close_trade(bot_state, action_id: str, message: str):
    if action_id.startswith('TRADE'):
        tradeDetails = bot_state.get_var(action_id)
        tradeDetails["status"] = message
        bot_state.set_var(action_id, tradeDetails)
        for person in {tradeDetails["seller"], tradeDetails["buyer"], tradeDetails["broker"], tradeDetails["senderId"]} - {''}:
            if bot_state.getUserTrade(person) == action_id: # they may be in a newer trade
                bot_state.unlockUser(person)
                bot_state.setUserTrade(person, "")
    elif action_id.startswith('TXID'):
        tx_details = bot_state.get_tx_var(action_id)
        tx_details["status"] = message
        bot_state.set_tx_var(action_id, tx_details)
        bot_state.remove_timer(tx_details['payment_timeout'])
        item_details = bot_state.get_item_details(tx_details['item_id'])
        if not item_details:
            return True # the seller removed it
        if message == 'close[delivered]' or message == 'close[success_after_intervention]':
            item_details['stock'] = max(0, item_details['stock'] - 1)
            item_details['lockedStock'] = max(0, item_details['lockedStock'] - 1)
        elif message == 'close[success]':
            item_details['status'] = message
        else:
        #elif message in ['close[no_seller_response]', 'close[payment_timeout]', 'close[user_initiated]' , 'close[fail_after_intervention]']:
            item_details['lockedStock'] = max(0, item_details['lockedStock'] - 1)
        bot_state.add_item(tx_details['item_id'], item_details)
    return True

description = "Cancels the current Trade going on"
aliases = ['/cancel']
enabled = True
hidden = True
OperaterCommand = False

# close[delivered] = Product has been delivered
# close[success_after_intervention] = Manual intervention was need during the trade, but was success
# close[user_initiated] = a user terminated the trade
# close[manual_delivery_timeout] = Seller failed to prodvide the goods in time
# close[insuff_funds_receieved] = buyer sent too little and not the rest in time
# close[payment_expired] = nothing was paid in time