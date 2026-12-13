from telegram import Update
from telegram.ext import CallbackContext
from decimal import Decimal
from imports.utils import DECIMALS, calc_fee, fee_rate, is_number

async def execute(update: Update, context: CallbackContext, bot_state) -> None:
    amount = is_number(context.args[0].replace(',', '')) if context.args else None
    if amount is None:
        await update.message.reply_text("Enter an amount\nEx: /fee 10")
        return
    if amount is False or amount <= 0:
        await update.message.reply_text("Please input a valid Amount")
        return
    results = {} # coins with the same result share a line
    for currency in DECIMALS:
        fee = calc_fee(amount, fee_rate(bot_state.config, currency), currency, True)
        results.setdefault((fee.normalize(), (Decimal(amount) + fee).normalize()), []).append(currency)
    lines = [f"{', '.join(currencies)}\nFee: {fee:f}\nBuyer pays: {total:f}" for (fee, total), currencies in results.items()]
    await update.message.reply_text(f"For a trade amount of {amount}:\n\n" + "\n\n".join(lines) + "\n\nNetwork fees are taken from what the seller gets. A broker's fee comes on top.")

description = "Calculate the escrow fee and what the buyer pays"
aliases = ['/tax', '/nirmala', '/fee']
enabled = False
hidden = True
OperaterCommand = False
