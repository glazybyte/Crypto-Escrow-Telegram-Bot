from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import CallbackContext


from globalState import GlobalState

DELETE_AFTER = 2*24*60*60 # seconds

async def execute(update: Update, context: CallbackContext, bot_state: GlobalState) -> None:
    if len(context.args)>0:
        user_input = context.args[0]
    else:
        await update.message.reply_text("Enter a item ID")
        return
    item_details = bot_state.get_item_details(user_input)
    if not item_details or item_details['toggle'] == 'disabled':
        await update.message.reply_text("Invalid Item ID")
        return
    if item_details['seller'] != str(update.message.from_user.id):
        await update.message.reply_text("Another delusion of yours to remove someone else's item.")
        return
    # Hidden right away, deleted later: orders that aren't delivered yet still need it
    item_details['toggle'] = "disabled"
    bot_state.add_item(user_input, item_details)
    bot_state.add_timeout(DELETE_AFTER, user_input)
    await update.message.reply_text(f"Item with id `{user_input}` removed!", parse_mode=ParseMode.MARKDOWN)

def timeout_up(context, bot, bot_state: GlobalState):
    item_details = bot_state.get_item_details(context)
    if not item_details or item_details['toggle'] != 'disabled':
        return
    if item_details['lockedStock'] > 0:
        bot_state.add_timeout(DELETE_AFTER, context)
        return
    bot_state.remove_item(context)

description = "Check ping for bot"
aliases = ['/delistitem', '/dl']
enabled = False
hidden = True
OperaterCommand = False
