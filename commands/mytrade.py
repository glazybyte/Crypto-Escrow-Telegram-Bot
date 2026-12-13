from decimal import Decimal

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import CallbackContext

from commands.escrow import CURRENCIES, HEADER, ROLES, approval_message, buttons, expected_input, total
from globalState import GlobalState
from imports.utils import md

QUESTIONS = {
    'buyer_id': "Send the ID of the Buyer",
    'seller_id': "Send the ID of the Seller",
    'tradeDetails': "Explain the trade in detail",
    'tradeAmount': "Enter the trade amount",
    'brokerfee': "Enter your fee in Percentage (0-40) of total amount",
    'seller_address': "Enter your {currency} address to receive the funds on after trade",
    'broker_address': "Enter your {currency} address to receive the funds on after trade",
}

def next_step(trade, role, user_id):
    """What happens next, as this person sees it: (text, buttons). The same order as in commands/escrow.py"""
    def done(step):
        return trade[f'step{step}'] == 'done'
    sender = user_id == trade['senderId']
    currency = trade['currency']

    question = expected_input(trade, user_id)
    if question:
        return QUESTIONS[question].format(currency=currency), []
    if not done(1):
        return "Choose your role", [(name.capitalize(), option) for option, name in ROLES.items()]
    if not done(4) and sender:
        return "Select the Crypto for trade to be made on", [(name, option) for option, name in CURRENCIES.items()]
    if not done(5):
        return "The trade is still being set up", []
    if not done(6):
        waiting_for = [person for person in ('seller', 'buyer') if trade[f'{person}Approval'] != True]
        return f"Waiting for the {' and the '.join(waiting_for)} to approve the trade", []
    if not done(7):
        waiting_for = [person for person in ('seller', 'broker') if trade[person] and not trade[f'{person}Address']]
        return f"Waiting for the {' and the '.join(waiting_for)} to enter their {currency} address", []

    if trade['status'] == 'open':
        received = Decimal(trade.get('received') or 0)
        missing = f"{Decimal(trade['tradeAmount']) - received:f}"
        part = f"We have received {received:f} {currency} so far. " if received else ''
        if role != 'buyer':
            return f"{part}Waiting for the buyer to pay. Do NOT deliver yet", []
        pay = f"{part}Send exactly `{missing}` *{currency}* to this wallet:\n`{trade['ourAddress']}`\n\nIf sending from an Exchange, add its fee on top."
        if done(8):
            return f"We are checking for your payment.\n\nIf you haven't sent it yet: {pay}", []
        return f"{pay} Once you have sent it, click the button below", [("I have Sent", 'option_8')]

    # Paid
    if done(10):
        return "The buyer has confirmed, but the payment to the seller needs a look from support", []
    if not done(9):
        if role == 'seller':
            return "The buyer has paid, the money is in our escrow wallet. Deliver the product, then click the button below", [("I have Sent", 'option_9')]
        return "The payment has arrived. Waiting for the seller to deliver", []
    if trade.get('disputed'):
        if role == 'buyer':
            return "You reported a problem. Only click the button below if it is solved, it pays the seller", [("Solved, pay seller", 'option_10')]
        return "The buyer reported a problem with the product. If it can't be solved, support decides who gets the money", []
    if role == 'buyer':
        return "The seller says to have delivered. If it works click 'I Confirm', it pays the seller. If something is wrong click 'I have a Problem'", [("I Confirm", 'option_10'), ("I have a Problem", 'option_26')]
    return "Delivered. Waiting for the buyer to confirm", []

async def execute(update: Update, context: CallbackContext, bot_state: GlobalState) -> None:
    if not update.message:
        return # an edited message
    user_id = str(update.message.from_user.id)
    if update.message.from_user.id != update.message.chat_id:
        await update.message.reply_text("This command is only for private messages")
        return
    trade_id = bot_state.getUserTrade(user_id)
    trade = bot_state.get_var(trade_id) if trade_id else None
    if not trade:
        await update.message.reply_text("You have no ongoing Escrow. Start one with /escrow")
        return
    if trade['status'] not in ('open', 'open[paid]'):
        await update.message.reply_text(f"{trade_id} is already closed. Use /cancel once to be free for a new one")
        return
    if expected_input(trade, user_id):
        bot_state.clear_waiting_for_input(user_id) # what they type next is for the trade, not for another command

    role = next((person for person in ('seller', 'buyer', 'broker') if trade[person] == user_id), '')
    if trade['step5'] == 'done' and trade['step6'] != 'done' and role in ('seller', 'buyer') and trade[f'{role}Approval'] != True:
        text, markup = approval_message(trade_id, trade, role)
        await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN, reply_markup=markup)
        return

    lines = [f"Trade: `{trade_id}`"]
    if role:
        lines.append(f"Your role: {role.capitalize()}")
    for person in ('seller', 'buyer', 'broker'):
        # With a broker, the seller and the buyer only know the broker
        hidden = trade['brokerTrade'] and role != 'broker' and person != 'broker'
        if trade[person] and person != role and not hidden:
            lines.append(f"{person.capitalize()}: {md(trade[f'{person}_username'])}")
    if trade['step5'] == 'done':
        # From step 7 on the fee is already part of tradeAmount
        amount = Decimal(trade['tradeAmount']) if trade['step7'] == 'done' else total(trade)
        lines.append(f"Amount: {amount:f} {trade['currency']} (fees included)")
    if trade['tradeDetails']:
        lines.append(f"Agreement: {md(trade['tradeDetails'])}")
    text, rows = next_step(trade, role, user_id)
    lines.append(f"\n*Next:* {text}")
    can_cancel = trade['status'] == 'open' and not trade.get('received')
    lines.append("\nTo stop this trade use /cancel" if can_cancel else f"\nProblems? Use /contact and mention `{trade_id}`")
    await update.message.reply_text(HEADER + "\n".join(lines), parse_mode=ParseMode.MARKDOWN, reply_markup=buttons(trade_id, *rows) if rows else None)

description = "Shows your current trade and sends its button again"
aliases = ['/mytrade', '/mt']
enabled = True
hidden = True
OperaterCommand = False
