from telegram import Update
from telegram.error import TelegramError
from telegram.ext import CallbackContext
import importlib

import transaction_checker_at_interval as shop_orders
from commands import buy, escrow
from globalState import GlobalState

async def button_click(update: Update, context: CallbackContext, bot_state: GlobalState):
    """Buttons of trades and orders look like "option_10|TRADE123", so they work no matter what else
    the user did or whether the bot restarted. Each handler checks who is clicking and the current step."""
    query = update.callback_query
    user_id = str(query.from_user.id)
    option, _, action_id = query.data.partition('|')
    if not action_id and option in escrow.OPTIONS:
        action_id = bot_state.getUserTrade(user_id) # sent before buttons had IDs

    if action_id.startswith('TRADE'):
        await escrow.button(update, context, bot_state, action_id, option)
    elif action_id.startswith('TXID'):
        module = buy if option in buy.OPTIONS else shop_orders
        await module.button(update, context, bot_state, action_id, option)
    else:
        button_context = bot_state.get_waiting_for_input_context(user_id)
        if bot_state.get_waiting_for_input_type(user_id) != 'button' or query.message.message_id != button_context['message_id'] or query.message.chat_id != button_context['chat_id']:
            await query.answer(text="This button has expired, use the command again")
            return
        module = importlib.import_module(bot_state.get_waiting_for_cmd(user_id))
        await module.button(update, context, bot_state)
    try:
        await query.answer() # stops the loading animation
    except TelegramError:
        pass # the handler already answered
