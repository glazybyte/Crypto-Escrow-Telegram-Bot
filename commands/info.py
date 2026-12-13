from telegram import Update
from telegram.ext import CallbackContext

from imports.utils import USDT_BSC_EXTRA, fee_rate

async def execute(update: Update, context: CallbackContext, bot_state) -> None:
    def percent(currency):
        return f"{(fee_rate(bot_state.config, currency) * 100).normalize():f}%"
    help_text = (
        "This bot acts as middle-man for your trade by holding the agreed amount in our wallet, upon succesful delivery & confirmation by buyer, bot will release funds automatically\n\nOfcourse in an event where buyer denies to release funds, we will check delivery and working proof by seller and release the payment manually \n\nCurrently accepted payments are LTC, SOL, BNB, DOGE and USDT (Solana or BSC)."
        f"\nEscrow fee: {percent('LTC')} for LTC, SOL, BNB and DOGE, {percent('USDT')} for USDT (plus {USDT_BSC_EXTRA} USDT on BSC).\nThe buyer pays it on top of the trade amount. Use /fee <amount> to see the total"
    )
    await update.message.reply_text(help_text)

description = "Information about Bot"
aliases = ['/info']
enabled = False
hidden = True
OperaterCommand = False
