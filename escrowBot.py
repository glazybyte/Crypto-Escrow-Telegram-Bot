import os, threading, traceback, importlib, asyncio
from functools import partial

# Configure APScheduler BEFORE importing Application
# This prevents the timezone error on Windows systems  
import pytz
import apscheduler.util

# Monkey-patch astimezone to handle non-pytz timezones
original_astimezone = apscheduler.util.astimezone

def patched_astimezone(tz):
    """
    Patched version of astimezone that returns pytz.UTC for any timezone.
    This avoids APScheduler's requirement that all timezones must be from pytz library.
    """
    # Always return pytz.UTC to avoid compatibility issues
    return pytz.UTC

apscheduler.util.astimezone = patched_astimezone

# Also patch get_localzone to return pytz.UTC
try:
    import tzlocal
    original_get_localzone = tzlocal.get_localzone
    tzlocal.get_localzone = lambda: pytz.UTC
except (ImportError, AttributeError):
    pass

from telegram.ext import Application, CommandHandler, CallbackQueryHandler, MessageHandler, filters
from dotenv import load_dotenv, set_key
from transaction_checker_at_interval import execute
from imports.payouts import flag_forgotten_orders
from globalState import GlobalState
from imports.utils import log_message, private_key_gen
from imports.async_bridge import set_main_loop
from handlers.timer_handler import timer_handler_init
from handlers.button_handler import button_click
from handlers.input_handler import user_input

from decimal import Decimal

def load_commands():
    command_files = os.listdir('commands')
    command_modules = []

    for file in command_files:
        if file.endswith('.py') and not file.startswith('__'):
            module_name = f"commands.{file[:-3]}"
            module = importlib.import_module(module_name)
            command_modules.append(module)

    return command_modules

def main():
    try:
        # Create and set event loop for APScheduler compatibility
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
        
        print('trying to Start Bot...\n\n')
        load_dotenv()
        
        if os.getenv('PRIVATE_KEY') == 'not_set':
            print('Private Key not set. Generating one...')
            set_key('.env', 'PRIVATE_KEY', private_key_gen())
            load_dotenv(override=True)
            print("PRIVATE_KEY saved in .env. BACK UP THAT FILE: without this key no escrow wallet can be opened\n\n")
        if os.getenv('SOLANA_FEE_PAYER_SECRET') == 'not_set':
            from imports.solwalletgen import generate_solana_wallet
            print('Solana Wallet not set. Generating one...')
            wallet = generate_solana_wallet()
            set_key('.env', 'SOLANA_FEE_PAYER_SECRET', wallet['private_key'])
            load_dotenv(override=True)
            print(f"Its key is saved in .env as SOLANA_FEE_PAYER_SECRET. BACK UP THAT FILE\nAddress to send SOL for fees to: {wallet['public_address']}\n\n")
        if os.getenv('BSC_FEE_PAYER_SECRET') == 'not_set':
            from imports.bscwalletgen import generate_bsc_wallet
            print('BSC Wallet not set. Generating one...')
            wallet = generate_bsc_wallet()
            set_key('.env', 'BSC_FEE_PAYER_SECRET', wallet['private_key'])
            load_dotenv(override=True)
            print(f"Its key is saved in .env as BSC_FEE_PAYER_SECRET. BACK UP THAT FILE\nAddress to send BNB for fees to: {wallet['address']}\n\n")

        bot_state = GlobalState(os.getenv('ENABLEDB'), os.getenv('HOST'), int(os.getenv('PORT')), os.getenv('USER'), os.getenv('PASSWORD'), os.getenv('DATABASE'))

        async def post_init(application):
            # Runs once inside PTB's real running event loop (after initialize(),
            # before polling starts). This is where we point the async_bridge at
            # the loop, and only then start the background threads - starting them
            # any earlier risks a restored pending-trade timer firing a bot call
            # before there's a loop for call_bot() to dispatch onto.
            set_main_loop(asyncio.get_running_loop())

            thread = threading.Thread(target=execute, args=(bot_state, application.bot))
            thread.daemon = True
            thread.start()

            interval_handler_thread = threading.Thread(target=timer_handler_init, args=(bot_state, application.bot))
            interval_handler_thread.daemon = True
            interval_handler_thread.start()

        # Initialize Application (v22.8 API, replacement for Updater)
        # astimezone is patched above to handle pytz.UTC properly
        app = Application.builder().token(os.getenv('BOT_TOKEN')).post_init(post_init).build()

        bot_state.load_config("admin.config")
        if bot_state.enabledb:
            try:
                repaired = bot_state.database.repair_locked_stock()
                if repaired:
                    print(f"Freed stock that was reserved by mistake: {', '.join(repaired)}")
            except Exception as e:
                log_message(f"Checking reserved stock failed: {e}", "error_log", True)
            try:
                bot_state.watch_open_trades()
            except Exception as e:
                log_message(f"Watching open trades failed: {e}", "error_log", True)
            try:
                flag_forgotten_orders(bot_state)
            except Exception as e:
                log_message(f"Looking for forgotten orders failed: {e}", "error_log", True)
        # bot_state.set_var('TRADE095341922081', {'seller': '7206602140', 'buyer': '1528591668', 'broker': '6280011468', 'brokerTrade': True, 'seller_username': 'addylad6969', 'buyer_username': 'Noone1116', 'broker_username': 'addylad6725', "timestamp": 1740502165, 'tradeDetails': 'vsvs', 'currency': 'SOL (Solana)', 'tradeAmount': Decimal('103'), 'sellerAddress': 'CQ1GcrLym5NWySFjnTP8s28c8aJS7q1nHSmc1VXHA5ho', 'brokerAddress': 'HJFFFcrLym5NWySFjnTP8s28c8aJS7q1nHSmc1VXHA5yt', 'ourAddress': '', 'internalId': '', 'senderId': '6280011468', 'fee': Decimal('1'), 'fee_percentage': 0.01, 'broker_fee': Decimal('2'), 'broker_fee_percentage': Decimal('0.02'), 'step1': 'done', 'step2': 'done', 'step3': 'done', 'step4': 'done', 'step5': 'done', 'step6': '', 'step7': '', 'step8': '', 'step9': '', 'step10': '', 'sellerApproval': '', 'sellerApprovalId': '', 'buyerApproval': '', 'buyerApprovalId': '', 'status': 'open', '__last_access': 1740388893})
        # bot_state.add_item('ITEM501702843172', {'title': 'Tryhackme 2x 1month vouchers', 'description': 'Vouchers for tryhackme.com with a bumper discount of 78percent', 'type': 'automatic', 'seller': '6280011468', 'stock': 1, 'lockedStock': 0, 'stockList': ['jyfyju'], 'toggle': 'enabled', 'price': '100', 'sellerAddress': 'CQ1GcrLym5NWySFjnTP8s28c8aJS7q1nHSmc1VXHA5ho', 'currency': 'USDT (BSC Bep-20)', 'tags': 'none', 'item_id': 'ITEM501702843172', '__last_access': 1740409011})   
        
        # Load and register command handlers
        command_modules = load_commands()
        for module in command_modules:
            if hasattr(module, 'execute') and hasattr(module, 'aliases'):
                for alias in module.aliases:
                    handler = partial(module.execute, bot_state=bot_state)
                    app.add_handler(CommandHandler(alias.lstrip('/'), handler))
            elif hasattr(module, 'commands'):  
                for cmd in module.commands:
                    handler = partial(cmd['function'], bot_state=bot_state)
                    for alias in cmd['aliases']:
                        app.add_handler(CommandHandler(alias.lstrip('/'), handler))

        # Register button click handler
        button_click_handler = partial(button_click, bot_state=bot_state)
        app.add_handler(CallbackQueryHandler(button_click_handler, pattern='^option_.*'))
        
        # Register text message handler
        user_input_handler = partial(user_input, bot_state=bot_state)
        app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, user_input_handler))
        
        # Start the bot (this manages its own event loop)
        print('Bot has been initialized successfully...')
        app.run_polling()
        
    except Exception as e:
        error_message = f"An error occurred: {str(e)}\n"
        error_message += ''.join(traceback.format_exception(None, e, e.__traceback__))
        
        # Log the detailed error message
        log_message(error_message, "error_log", True)

if __name__ == '__main__':
    main()