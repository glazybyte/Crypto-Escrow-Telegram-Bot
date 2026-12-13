from telegram import Update
from telegram.ext import CallbackContext
import importlib

from commands import escrow
from globalState import GlobalState

async def user_input(update: Update, context: CallbackContext, bot_state: GlobalState):
    if not update.message:
        return # an edited message
    user_id = update.message.from_user.id
    if bot_state.get_waiting_for_input_type(user_id) == 'text':
        module = importlib.import_module(bot_state.get_waiting_for_cmd(user_id))
        await module.handle_input(update, context, bot_state)
    elif update.message.chat_id == user_id:
        await escrow.handle_input(update, context, bot_state) # does nothing unless the user's trade needs an answer
