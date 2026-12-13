from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import CallbackContext
import asyncio
import time
import random
from decimal import Decimal

from globalState import GlobalState
from imports.utils import calc_fee, can_pay_to, fee_rate, fits_currency, is_number, is_valid_user, log_message, md, send, validate_text
from imports.wallet_utils import generateWallet
from imports.payouts import DISPUTE_TIME, TRADE_REMINDER, alert_stuck_money, set_step_timer, start_payout
from commands.cancel import close_trade

HEADER = "━━━━⍟𝗘𝘀𝗰𝗿𝗼𝘄 𝗦𝗵𝗶𝗲𝗹𝗱⍟━━━━\n"
UNREACHABLE = "Couldnt message the other person, make sure they have ran /start atleast once"

ROLES = {'option_1': 'seller', 'option_2': 'buyer', 'option_25': 'broker'}
CURRENCIES = {
    'option_3': 'LTC',
    'option_11': 'SOL (Solana)',
    'option_12': 'USDT (Solana)',
    'option_13': 'BNB (BSC Bep-20)',
    'option_14': 'USDT (BSC Bep-20)',
    'option_15': 'DOGE',
}
# Change the Solana and BSC ones to only higher, never lower
MINIMUMS = {
    'LTC': '0.025',
    'SOL (Solana)': '0.02',
    'USDT (Solana)': '2',
    'BNB (BSC Bep-20)': '0.005',
    'USDT (BSC Bep-20)': '2',
    'DOGE': '1',
}
OPTIONS = {*ROLES, *CURRENCIES, 'option_4', 'option_5', 'option_6', 'option_7', 'option_8', 'option_9', 'option_10', 'option_26'}

def buttons(tradeId, *rows):
    """Every button carries its trade, so it keeps working after other commands or a restart."""
    return InlineKeyboardMarkup([[InlineKeyboardButton(text, callback_data=f"{option}|{tradeId}")] for text, option in rows])

def name_of(user):
    return user.username if user.username else user.full_name

def total(tradeDetails):
    return Decimal(tradeDetails['tradeAmount']) + Decimal(tradeDetails['fee'])

def percent(value):
    return f"{Decimal(value) * 100:f}%"

async def show(query, text, **kwargs):
    """Replaces the message a button belongs to, or sends a new one if that isn't possible."""
    try:
        await query.edit_message_text(text=text, **kwargs)
    except TelegramError:
        await send(query.get_bot(), query.from_user.id, text, **kwargs)

async def tell_broker(bot, tradeDetails, text, **kwargs):
    if tradeDetails['brokerTrade']:
        await send(bot, tradeDetails['broker'], text, **kwargs)

async def tell_everyone(bot, tradeDetails, text):
    for person in {tradeDetails['seller'], tradeDetails['buyer'], tradeDetails['broker']} - {''}:
        await send(bot, person, text)

def expected_input(tradeDetails, user_id):
    """What this user has to type next, worked out from the trade itself. None if nothing."""
    if not tradeDetails or tradeDetails['status'] != 'open':
        return None
    def done(step):
        return tradeDetails[f'step{step}'] == 'done'
    if user_id == tradeDetails['senderId'] and done(1):
        if not done(2):
            if user_id == tradeDetails['seller'] or (tradeDetails['brokerTrade'] and tradeDetails['seller']):
                return 'buyer_id'
            return 'seller_id'
        if not done(3):
            return 'tradeDetails'
        if done(4) and not done(5):
            return 'brokerfee' if tradeDetails['brokerTrade'] and tradeDetails['tradeAmount'] else 'tradeAmount'
    if done(6) and not done(7):
        if user_id == tradeDetails['seller'] and not tradeDetails['sellerAddress']:
            return 'seller_address'
        if user_id == tradeDetails['broker'] and not tradeDetails['brokerAddress']:
            return 'broker_address'
    return None

async def execute(update: Update, context: CallbackContext, bot_state: GlobalState) -> None:
    user = update.message.from_user
    user_id = str(user.id)
    if user.id != update.message.chat_id:
        await update.message.reply_text(
            text=f"This command is only for private messages"
        )
        return
    if bot_state.getUserTrade(user_id) != '':
        await update.message.reply_text(
            text="You are currently locked due to your ongoing trade, see /mytrade"
        )
        return

    tradeDetails = {
        "seller" : '',
        "buyer" : '',
        "broker" : '',
        "brokerTrade": False,
        "seller_username" : '',
        "buyer_username" : '',
        "broker_username" : '',
        "timestamp": int(time.time()),
        "tradeDetails" : '',
        "currency" : '',
        "tradeAmount" : '',
        "sellerAddress": "",
        "brokerAddress": "",
        "ourAddress": "",
        "internalId" : '',
        "senderId": user_id,
        "fee": 0,
        "fee_percentage": 0,
        "broker_fee": 0,
        "broker_fee_percentage": 0,
        "step1": "",
        "step2": "",
        "step3": "",
        "step4": "",
        "step5": "",
        "step6": "",
        "step7": "",
        "step8": "",
        "step9": "",
        "step10": "",
        "sellerApproval": "",
        "sellerApprovalId": "",
        "buyerApproval": "",
        "buyerApprovalId": "",
        "status": "open" #close[completed], close[input_error], close[user_cancel], close[unsent_message]
    }
    tradeId = "TRADE"+''.join([str(random.randint(0, 9)) for _ in range(12)])
    bot_state.set_var(tradeId, tradeDetails)
    bot_state.setUserTrade(user_id, tradeId)
    bot_state.lockUser(user_id)

    await update.message.reply_text(
        text=HEADER + "Alrighty Right! Its time for a trade \n\n Your role??",
        reply_to_message_id=update.message.message_id,
        reply_markup=buttons(tradeId, ("Seller", 'option_1'), ("Buyer", 'option_2'), ("Broker", 'option_25'))
    )

async def button(update: Update, context: CallbackContext, bot_state: GlobalState, tradeId: str, option: str) -> None:
    """Callback for handling button clicks."""
    query = update.callback_query
    bot = context.bot
    user_id = str(query.from_user.id)
    tradeDetails = bot_state.get_var(tradeId)

    if not tradeDetails or tradeDetails['status'] not in ['open', 'open[paid]']:
        await query.answer(text="This trade is not active anymore", show_alert=True)
        return
    def done(step):
        return tradeDetails[f'step{step}'] == 'done'
    # Another command may still be waiting for text from this person, the trade comes first now
    expect_text = bot_state.clear_waiting_for_input

    if option in ROLES:
        if done(1) or user_id != tradeDetails['senderId']:
            return
        role = ROLES[option]
        tradeDetails['step1'] = 'done'
        tradeDetails[role] = user_id
        tradeDetails[f'{role}_username'] = name_of(query.from_user)
        tradeDetails['brokerTrade'] = role == 'broker'
        bot_state.set_var(tradeId, tradeDetails)
        expect_text(user_id)
        other = 'Buyer' if role == 'seller' else 'Seller'
        await show(query, HEADER + f"Alright, you're the {role.capitalize()}.\n\nSend the ID of the {other}:")

    elif option in CURRENCIES:
        if done(4) or not done(3) or user_id != tradeDetails['senderId']:
            return
        currency = CURRENCIES[option]
        tradeDetails['step4'] = 'done'
        tradeDetails['currency'] = currency
        tradeDetails['fee_percentage'] = str(fee_rate(bot_state.config, currency))
        bot_state.set_var(tradeId, tradeDetails)
        expect_text(user_id)
        await show(query, HEADER + f"Alrighty Right, Selected Crypto is {currency}.\nFee: *{percent(tradeDetails['fee_percentage'])}* \n\nEnter the amount of {currency} for trade:", parse_mode=ParseMode.MARKDOWN)

    elif option in ('option_4', 'option_5', 'option_6', 'option_7'):
        role = 'seller' if option in ('option_4', 'option_5') else 'buyer'
        if done(6) or not done(5) or user_id != tradeDetails[role] or tradeDetails[f'{role}Approval'] == True:
            return
        if option in ('option_5', 'option_7'):
            tradeDetails[f'{role}Approval'] = False
            bot_state.set_var(tradeId, tradeDetails)
            close_trade(bot_state, tradeId, "close[user_declined]")
            await send(bot, user_id, "Oh that's a bummer...\n Hope to see you again soon!")
            await send(bot, tradeDetails['buyer' if role == 'seller' else 'seller'], "Other Party Declined the trade, Trade has been canceled")
            await tell_broker(bot, tradeDetails, f"{role.capitalize()} has denied the trade")
            return
        tradeDetails[f'{role}Approval'] = True
        bot_state.set_var(tradeId, tradeDetails)
        await tell_broker(bot, tradeDetails, f"{role.capitalize()} has accepted the trade")
        if not (tradeDetails['buyerApproval'] == True and tradeDetails['sellerApproval'] == True):
            await send(bot, user_id, HEADER + "Alrighty Right! You have accepted the Trade, we are now waiting for other party's approval")
            return

        # Both approved, now the addresses are needed
        tradeDetails['step6'] = 'done'
        bot_state.set_var(tradeId, tradeDetails)
        part = " & broker" if tradeDetails['brokerTrade'] else ''
        both = HEADER + "Alrighty Right! Both parties have accepted the trade"
        reached = [
            await send(bot, tradeDetails['buyer'], f"{both} \nWaiting for seller{part} to enter their {tradeDetails['currency']} wallet address"),
            await send(bot, tradeDetails['seller'], f"{both}\nSince you're the seller enter your {tradeDetails['currency']} address to receive the funds on after trade"),
        ]
        expect_text(tradeDetails['seller'])
        if tradeDetails['brokerTrade']:
            reached.append(await send(bot, tradeDetails['broker'], f"{both}\nSince you're the broker enter your {tradeDetails['currency']} address to receive the funds on after trade"))
            expect_text(tradeDetails['broker'])
        if not all(reached):
            close_trade(bot_state, tradeId, "close[couldnt_message]")
            await tell_everyone(bot, tradeDetails, UNREACHABLE)

    elif option == 'option_8':
        if not done(7) or user_id != tradeDetails['buyer']:
            return
        with bot_state.lock(tradeId): # the payment may be noticed at this very moment
            tradeDetails = bot_state.get_var(tradeId)
            paid = tradeDetails['status'] != 'open'
            if not paid and tradeDetails['step8'] != 'done':
                tradeDetails['step8'] = 'done'
                bot_state.add_address_to_check_queue(tradeDetails['ourAddress'], tradeId, tradeDetails['currency'], claimed=True)
                bot_state.set_var(tradeId, tradeDetails)
            elif not paid:
                return
        if paid:
            await query.answer(text="We already received your payment")
            return
        await send(bot, tradeDetails['buyer'], HEADER + "Alrighty Right! We will check your payment status every few minutes now until we receive it, once confirmed in Blockchain, we will notify you and seller")
        text = HEADER + "Buyer says to have sent the payment, we are yet to confirm it in blockchain, we will notify when we confirm in blockchain"
        await send(bot, tradeDetails['seller'], text + " \n\n NOTE: *DO NOT* send the item/product YET", parse_mode=ParseMode.MARKDOWN)
        await tell_broker(bot, tradeDetails, text)

    elif option == 'option_9':
        if done(9) or tradeDetails['status'] != 'open[paid]' or user_id != tradeDetails['seller']:
            return
        message = await send(bot, tradeDetails['buyer'],
            HEADER + "The Seller says to have sent you the product. \n\n Click the button below to confirm the product is working. \n\n When you click this button we will release the payment to the seller. If something is wrong, click 'I have a Problem' instead",
            reply_markup=buttons(tradeId, ("I Confirm", 'option_10'), ("I have a Problem", 'option_26'))
        )
        if not message:
            with bot_state.lock(tradeId):
                tradeDetails = bot_state.get_var(tradeId)
                tradeDetails['buyer_unreachable'] = True
                bot_state.set_var(tradeId, tradeDetails)
            await send(bot, tradeDetails['seller'], f"We couldn't reach the buyer. Keep your proof of delivery, try the button again later, or use /contact and mention {tradeId}")
            return
        with bot_state.lock(tradeId): # a reminder may go out at this very moment
            tradeDetails = bot_state.get_var(tradeId)
            if tradeDetails['status'] != 'open[paid]' or tradeDetails['step9'] == 'done':
                return
            tradeDetails.update(step9='done', reminded=False, needs_owner='')
            set_step_timer(bot_state, tradeId, tradeDetails, TRADE_REMINDER)
        await send(bot, tradeDetails['seller'], HEADER + "Alrighty right! Asking buyer for confirmation")
        await tell_broker(bot, tradeDetails, HEADER + "Seller says to have sent the product, we are waiting for buyer to confirm it")

    elif option == 'option_10':
        if done(10) or not done(9) or tradeDetails['status'] != 'open[paid]' or user_id != tradeDetails['buyer']:
            return
        with bot_state.lock(tradeId):
            tradeDetails = bot_state.get_var(tradeId)
            tradeDetails['step10'] = 'done'
            bot_state.set_var(tradeId, tradeDetails)
        # Frees everyone from the trade and pays in the background. Seller and broker hear about it once they are paid
        reason = start_payout(bot_state, bot, tradeId)
        if reason:
            log_message(f"Payout of {tradeId} not started: {reason}", "error_log", True)
            await asyncio.to_thread(alert_stuck_money, bot_state, bot, tradeId, f"The buyer confirmed, but the seller could not be paid: {reason}")
            await send(bot, tradeDetails['buyer'], f"Something went wrong, please use /contact and mention {tradeId}")
            return
        await send(bot, tradeDetails['buyer'], "Alrighty Right! Releasing Payment to seller \n\nDont forget to recommend our services to your friends!!")
        text = HEADER + "Buyer has confirmed the product. We are sending your payment now and will message you as soon as it is on its way."
        await send(bot, tradeDetails['seller'], text)
        await tell_broker(bot, tradeDetails, text)

    elif option == 'option_26':
        if not done(9) or tradeDetails['status'] != 'open[paid]' or user_id != tradeDetails['buyer']:
            return
        with bot_state.lock(tradeId): # a reminder may go out at this very moment
            tradeDetails = bot_state.get_var(tradeId)
            if tradeDetails.get('disputed') or tradeDetails['status'] != 'open[paid]' or done(10):
                return
            tradeDetails['disputed'] = True
            set_step_timer(bot_state, tradeId, tradeDetails, DISPUTE_TIME)
        hours = DISPUTE_TIME // 3600
        # With a broker, the seller and the buyer only know the broker
        contact_buyer = f"the buyer ({tradeDetails['buyer_username']}, ID {tradeDetails['buyer']})"
        seller_name = f" ({tradeDetails['seller_username']})"
        if tradeDetails['brokerTrade']:
            contact_buyer = f"the broker ({tradeDetails['broker_username']}, ID {tradeDetails['broker']})"
            seller_name = " and the broker"
        seller_told = await send(bot, tradeDetails['seller'], HEADER + f"The buyer of {tradeId} has a problem with the product. Please contact {contact_buyer} and solve it within {hours} hours, after that support decides who gets the money.\n\nKeep your proof of delivery")
        if seller_told:
            text = f"We told the seller{seller_name}, they have {hours} hours to solve the problem. After that support decides who gets the money."
        else:
            text = "We can't reach the seller, so support has been notified and will decide who gets the money."
        await send(bot, tradeDetails['buyer'], HEADER + text + " Use /contact to explain what is wrong.\n\nOnly click the button below if the problem is solved, it pays the seller",
            reply_markup=buttons(tradeId, ("Solved, pay seller", 'option_10')))
        await tell_broker(bot, tradeDetails, HEADER + f"The buyer of {tradeId} has reported a problem with the product. Please help the seller ({tradeDetails['seller_username']}) and the buyer ({tradeDetails['buyer_username']}) to solve it within {hours} hours, after that support decides")
        if not seller_told:
            await asyncio.to_thread(alert_stuck_money, bot_state, bot, tradeId, f"The buyer reported a problem and the seller can't be reached. Decide who gets the money (/release {tradeId} pays the seller)")

async def handle_input(update: Update, context: CallbackContext, bot_state: GlobalState) -> None:
    """Handler to process user inputs"""
    user_id = str(update.message.from_user.id)
    user_input = update.message.text
    bot = context.bot
    tradeId = bot_state.getUserTrade(user_id)
    tradeDetails = bot_state.get_var(tradeId) if tradeId else None
    waiting_for = expected_input(tradeDetails, user_id)
    if not waiting_for:
        return
    is_input_valid = validate_text(input_text=user_input)
    if is_input_valid != True:
        await update.message.reply_text(is_input_valid)
        return

    if waiting_for in ('buyer_id', 'seller_id'):
        person = await is_valid_user(user_input, context=context)
        if not person:
            await update.message.reply_text(f"Not a valid user tch. Make sure they have ran /start atleast once on the bot.")
            return
        person = str(person)
        if person == tradeDetails['senderId']:
            await update.message.reply_text(f"Ah! Another delusion of yours to have trade with yourself... tch")
            return
        role = waiting_for[:-3]
        if person in (tradeDetails['seller'], tradeDetails['buyer']):
            await update.message.reply_text(f"Ah! Another delusion of yours to have trade with 2 \"same\" people... tch")
            return
        tradeDetails[role] = person
        tradeDetails[f'{role}_username'] = name_of(await bot.get_chat(person))
        if tradeDetails['brokerTrade'] and role == 'seller':
            bot_state.set_var(tradeId, tradeDetails)
            await update.message.reply_text(HEADER + "Alright. Send the ID of the Buyer:")
            return
        tradeDetails['step2'] = 'done'
        bot_state.set_var(tradeId, tradeDetails)
        await update.message.reply_text(HEADER + "Explain the trade in detail.\n(This is crucial if something goes wrong and manual intervention is needed.)")

    elif waiting_for == 'tradeDetails':
        if len(user_input) > 400:
            await update.message.reply_text(text=f"Only 400 Characters allowed")
            return
        tradeDetails['tradeDetails'] = user_input
        tradeDetails['step3'] = 'done'
        bot_state.set_var(tradeId, tradeDetails)
        await update.message.reply_text(
            HEADER + "Select the Crypto for trade to be made on",
            reply_markup=buttons(tradeId, *[(currency, option) for option, currency in CURRENCIES.items()])
        )

    elif waiting_for == 'tradeAmount':
        currency = tradeDetails['currency']
        amount_text = user_input.replace(",", "").strip()
        amount = is_number(amount_text)
        if amount is False:
            await update.message.reply_text(text=f"Please input a valid amount")
            return
        if not fits_currency(amount, currency):
            await update.message.reply_text(text=f"{currency} can't have that many digits after the point")
            return
        if amount < Decimal(MINIMUMS[currency]):
            await update.message.reply_text(text=f"minimum amount for {currency} is {MINIMUMS[currency]}")
            return
        tradeDetails['tradeAmount'] = amount_text
        tradeDetails['fee'] = str(calc_fee(amount_text, tradeDetails['fee_percentage'], currency, True))
        if tradeDetails['brokerTrade']:
            bot_state.set_var(tradeId, tradeDetails)
            await update.message.reply_text(HEADER + "Alrighty Right. Enter your fee in Percentage (0-40) of total amount")
            return
        await ask_for_approval(bot, bot_state, tradeId, tradeDetails)

    elif waiting_for == 'brokerfee':
        fee = is_number(user_input)
        if fee is False:
            await update.message.reply_text(text=f"Please input a valid number")
            return
        if fee < 0 or fee > 40:
            await update.message.reply_text(text=f"Please input a number between 0 and 40")
            return
        tradeDetails['broker_fee_percentage'] = str(Decimal(user_input) / 100)
        tradeDetails['broker_fee'] = str(calc_fee(tradeDetails['tradeAmount'], tradeDetails['broker_fee_percentage'], tradeDetails['currency']))
        tradeDetails['tradeAmount'] = str(Decimal(tradeDetails['tradeAmount']) + Decimal(tradeDetails['broker_fee']))
        await ask_for_approval(bot, bot_state, tradeId, tradeDetails)

    else:
        await receive_address(update, bot, bot_state, tradeId, tradeDetails, waiting_for, user_input.strip())

def approval_message(tradeId, tradeDetails, role):
    """Asks the seller or the buyer to agree: (text, buttons)"""
    amount = f"`{total(tradeDetails):f}` *{tradeDetails['currency']}*"
    fees = f"{tradeDetails['fee']} ({percent(tradeDetails['fee_percentage'])})"
    if tradeDetails['brokerTrade']:
        fees += f"\n𝗕𝗿𝗼𝗸𝗲𝗿 𝗙𝗲𝗲:{tradeDetails['broker_fee']} ({percent(tradeDetails['broker_fee_percentage'])})"
        partner = f"𝗕𝗿𝗼𝗸𝗲𝗿: @{md(tradeDetails['broker_username'])}"
    elif role == 'seller':
        partner = f"𝗕𝘂𝘆𝗲𝗿: @{md(tradeDetails['buyer_username'])}"
    else:
        partner = f"𝗦𝗲𝗹𝗹𝗲𝗿: @{md(tradeDetails['seller_username'])}"
    approve, decline = ('option_4', 'option_5') if role == 'seller' else ('option_6', 'option_7')
    return (
        HEADER + f"Alrighty Right! It's time for a trade \n𝗧𝗿𝗮𝗱𝗲𝗜𝗗: `{tradeId}` \n\n𝗬𝗼𝘂𝗿 𝗥𝗼𝗹𝗲: {role.capitalize()} \n{partner}\n\n𝐓𝐫𝐚𝐝𝐞 𝐀𝐦𝐨𝐮𝐧𝐭: {amount}\n𝐓𝐫𝐚𝐝𝐞 𝐂𝐨𝐧𝐭𝐫𝐚𝐜𝐭: {md(tradeDetails['tradeDetails'])}\n𝗘𝘀𝗰𝗿𝗼𝘄 𝗙𝗲𝗲:{fees} \n\nOnce both parties have approved the trade we will proceed",
        buttons(tradeId, ("Approve", approve), ("Decline", decline))
    )

async def ask_for_approval(bot, bot_state, tradeId, tradeDetails):
    """Amount and fees are known, now the seller and the buyer have to agree."""
    tradeDetails['step5'] = 'done'
    bot_state.set_var(tradeId, tradeDetails)
    for role in ('seller', 'buyer'):
        if bot_state.getUserTrade(tradeDetails[role]) not in ('', tradeId):
            close_trade(bot_state, tradeId, "close[user_already_on_trade]")
            await send(bot, tradeDetails['senderId'], f"The {role} is already on a trade, ask them to finish/cancel that one first")
            return
    for role in ('seller', 'buyer'):
        bot_state.setUserTrade(tradeDetails[role], tradeId)

    for role in ('seller', 'buyer'):
        text, markup = approval_message(tradeId, tradeDetails, role)
        message = await send(bot, tradeDetails[role], text, reply_markup=markup, parse_mode=ParseMode.MARKDOWN)
        if not message:
            close_trade(bot_state, tradeId, "close[couldnt_message]")
            for person in {tradeDetails['seller'], tradeDetails['buyer'], tradeDetails['broker']} - {'', tradeDetails[role]}:
                await send(bot, person, f"Couldn't message the {role}. Make sure they have atleast ran /start first")
            return
        tradeDetails[f'{role}ApprovalId'] = message.message_id
    bot_state.set_var(tradeId, tradeDetails)
    await tell_broker(bot, tradeDetails, f"Asking for seller's and buyer's approval")

async def receive_address(update, bot, bot_state, tradeId, tradeDetails, waiting_for, address):
    """Seller's or broker's payout address. Once complete, the buyer gets the escrow wallet to pay to."""
    currency = tradeDetails['currency']
    if not can_pay_to(address, currency):
        hint = "\nWe can only pay to LTC addresses that start with ltc1q" if currency == 'LTC' else ''
        await update.message.reply_text(f"That's a invalid {currency} address{hint}")
        return
    role = waiting_for.split('_')[0]
    tradeDetails[f'{role}Address'] = address
    if tradeDetails['brokerTrade']:
        bot_state.set_var(tradeId, tradeDetails)
        await update.message.reply_text("Noted!")
        other = 'broker' if role == 'seller' else 'seller'
        missing = not tradeDetails[f'{other}Address']
        if missing:
            await send(bot, tradeDetails[other], f"Received {role.capitalize()}'s address, Enter yours!")
        await send(bot, tradeDetails['buyer'], f"Received {role.capitalize()}'s address" + (f", waiting for {other}'s address" if missing else ''))
        if missing:
            return

    amount = f"{total(tradeDetails):f}"
    try:
        wallet = generateWallet(tradeId, bot_state)
    except Exception as e:
        log_message(f"Wallet creation failed for {tradeId}: {e}", "error_log", True)
        wallet = None
    if not wallet:
        close_trade(bot_state, tradeId, "close[wallet_creation_failed]")
        await tell_everyone(bot, tradeDetails, "An error has occurred, please try again later")
        return
    tradeDetails['ourAddress'] = wallet
    tradeDetails['tradeAmount'] = amount
    tradeDetails['step7'] = 'done'
    bot_state.set_var(tradeId, tradeDetails)
    bot_state.add_address_to_check_queue(wallet, tradeId, currency) # from now on, not everyone taps "I have Sent"

    message = await send(bot, tradeDetails['buyer'],
        HEADER + f"Alrighty right! Now send exactly `{amount}` *{currency}* to the wallet below.\n\nOnce you have sent to our wallet, click the button below, the trade will proceed after we have received the funds \n\n`{wallet}`\n\n*NOTE:* If sending from an Exchange, be sure to withdraw this amount *plus Exchange's fee*\n\nThe trade is closed if the payment doesn't arrive within 24 hours.",
        reply_markup=buttons(tradeId, ("I have Sent", 'option_8')),
        parse_mode=ParseMode.MARKDOWN
    )
    if not message:
        close_trade(bot_state, tradeId, "close[couldnt_message]")
        await tell_everyone(bot, tradeDetails, UNREACHABLE)
        return
    text = HEADER + f"Alrighty right! Now *Buyer* is notified to send `{amount}` {currency} to our wallet address"
    await send(bot, tradeDetails['seller'], text, parse_mode=ParseMode.MARKDOWN)
    await tell_broker(bot, tradeDetails, text, parse_mode=ParseMode.MARKDOWN)


description = "Starts the Escrow process"
aliases = ['/escrow']
enabled = True
hidden = True
OperaterCommand = False
