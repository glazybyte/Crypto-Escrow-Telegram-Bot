"""Every payment out of an escrow wallet goes through here.

Life of a payout: start_payout() marks the trade release[sending], a background
thread sends the money and waits for confirmation, then the trade ends as
close[completed] / close[success] / close[refunded], or as release[failed] with
an alert to the owner. People are only told they were paid after it happened.

A retry never pays twice:
 - LTC, DOGE, SOL and USDT (Solana) pay everyone in one transaction, so if any
   money has left the wallet since the first attempt, we refuse to send again.
 - BSC needs one transfer per person. Transfer number N always uses nonce N of the
   escrow wallet, and a nonce can only be used once (see simple_bnb_transaction).
"""
import os, threading, time, traceback
from decimal import Decimal

import requests

from commands.cancel import close_trade
from imports.async_bridge import call_bot
from imports.utils import hide_secrets, log_message

SENDING = 'release[sending]'
FAILED = 'release[failed]'
BSC = ('BNB (BSC Bep-20)', 'USDT (BSC Bep-20)')
# A paid /escrow trade where nothing happens, in seconds. Counted from the payment, then again from the delivery
TRADE_REMINDER = 24*60*60 # the seller or buyer is reminded
TRADE_TIME = 3*24*60*60 # the owner is told
DISPUTE_TIME = 24*60*60 # same, after the buyer reported a problem
RETRY_WAIT = 120 # seconds, an unconfirmed Solana transaction is dead by then

_claim_lock = threading.Lock()
_send_lock = threading.Lock() # one payout at a time, they share the fee wallets
_active = set()


class PayoutError(Exception):
    """A payout that did not happen or could not be confirmed. The text is shown to the owner."""


def is_trade_id(action_id):
    return action_id.startswith('TRADE')

def load(bot_state, action_id):
    """The trade or shop order, or None."""
    if is_trade_id(action_id):
        return bot_state.get_var(action_id) or None
    if action_id.startswith('TXID'):
        return bot_state.get_tx_var(action_id)
    return None

def save(bot_state, action_id, details):
    if is_trade_id(action_id):
        bot_state.set_var(action_id, details)
    else:
        bot_state.set_tx_var(action_id, details)

def set_step_timer(bot_state, action_id, details, seconds):
    """A paid trade or order has one timer at a time, for the step it is waiting on.
    timeout_up() in transaction_checker_at_interval decides what happens then."""
    bot_state.remove_timer(details.get('product_confirmation_timeout'))
    details['product_confirmation_timeout'] = bot_state.add_timeout(seconds, action_id, 'transaction_checker_at_interval')
    save(bot_state, action_id, details)

def tx_link(currency, tx_hash):
    if not tx_hash:
        return ''
    if currency == 'LTC':
        return f"https://blockchair.com/litecoin/transaction/{tx_hash}"
    if currency == 'DOGE':
        return f"https://blockchair.com/dogecoin/transaction/{tx_hash}"
    if currency in BSC:
        return f"https://bscscan.com/tx/{tx_hash}"
    return f"https://solscan.io/tx/{tx_hash}"

def last_hash(payout):
    steps = (payout or {}).get('steps') or {}
    return steps[max(steps)][-1] if steps else ''

def wait_for_solana(signature, timeout=90):
    """Returns once the network confirmed the transaction, raises if it failed or never showed up."""
    end = time.time() + timeout
    while time.time() < end:
        try:
            status = requests.post("https://api.mainnet-beta.solana.com", timeout=15, json={
                "jsonrpc": "2.0", "id": 1, "method": "getSignatureStatuses",
                "params": [[signature], {"searchTransactionHistory": True}]
            }).json()['result']['value'][0]
        except Exception:
            status = None # RPC hiccup, ask again
        if status:
            if status.get('err'):
                raise PayoutError(f"Solana rejected the transaction: {status['err']}")
            if status.get('confirmationStatus') in ('confirmed', 'finalized'):
                return
        time.sleep(3)
    raise PayoutError(f"Transaction {signature} was sent but not confirmed in time")


def blocked_reason(action_id, details, kind, by_owner=False):
    """Why this payout must not start now, or None if it may."""
    status, payout = details['status'], details.get('payout') or {}
    if payout.get('state') == 'done':
        return f"This was already paid out ({payout['kind']}). {tx_link(details['currency'], last_hash(payout))}"
    if action_id in _active:
        return "A payout for this trade is running right now"
    if not details.get('ourAddress'):
        return "This trade has no escrow wallet yet"
    if payout and time.time() - payout['updated'] < RETRY_WAIT:
        return "The last attempt was moments ago, wait 2 minutes so it can't go out twice"
    if not by_owner:
        return None if status in ('open[paid]', 'close[delivered]') else f"Status is {status}"
    if kind == 'release' and status not in ('open[paid]', 'close[delivered]', SENDING, FAILED, 'close[completed]', 'close[success]', 'close[by owner]'):
        return f"Can't release a trade with status {status}, only refund it"
    return None

def start_payout(bot_state, bot, action_id, kind='release', to='', by_owner=False):
    """Claims the trade and pays in the background. Returns None when started, otherwise the reason it was not."""
    with _claim_lock:
        details = load(bot_state, action_id)
        if not details:
            return "Trade not found"
        reason = blocked_reason(action_id, details, kind, by_owner)
        if reason:
            return reason
        if kind == 'release':
            to = details.get('sellerAddress') or ''
            if not to and not is_trade_id(action_id):
                to = (bot_state.get_item_details(details['item_id']) or {}).get('sellerAddress', '')
            if not to:
                return "The seller's address is missing"
        _active.add(action_id)
    try:
        old_status, old = details['status'], details.get('payout') or {}
        # Transfers already made stay on record per destination, so a refused refund
        # does not make us forget how far a release got
        history = old.get('history') or {}
        if old:
            history[f"{old['kind']}:{old['to']}"] = {'steps': old['steps'], 'amount': old.get('amount')}
        earlier = history.get(f"{kind}:{to}") or {}
        steps = earlier.get('steps') or {}
        details['payout'] = {
            'kind': kind,
            'to': to,
            'state': 'sending',
            'updated': int(time.time()),
            'error': '',
            'by_owner': by_owner,
            'balance_before': old.get('balance_before'), # kept from the very first attempt
            'steps': steps,
            'amount': earlier.get('amount') if steps else None, # refunds only
            'history': history,
        }
        details['status'] = SENDING
        details['needs_owner'] = ''
        save(bot_state, action_id, details)
        bot_state.remove_address_from_queue(details['ourAddress']) # or our own transfer could look like a new payment
        _release_people(bot_state, action_id, old_status, kind)
        threading.Thread(target=_run, args=(bot_state, bot, action_id), daemon=True).start()
    except Exception:
        _active.discard(action_id)
        raise
    return None

def _release_people(bot_state, action_id, old_status, kind):
    """Nobody has anything left to do, so free both parties, the stock and the timers."""
    details = load(bot_state, action_id)
    for timer in ('payment_timeout', 'manual_timeout', 'product_confirmation_timeout'):
        if details.get(timer):
            bot_state.remove_timer(details[timer])
    if is_trade_id(action_id):
        close_trade(bot_state, action_id, SENDING)
        return
    if old_status.startswith('open') and bot_state.get_item_details(details['item_id']):
        close_trade(bot_state, action_id, 'close[delivered]' if kind == 'release' else 'close[refunded]')
        details = load(bot_state, action_id)
        details['status'] = SENDING
        save(bot_state, action_id, details)

def _run(bot_state, bot, action_id):
    try:
        # The lock only covers the sending, so a slow Telegram can't hold up other payouts
        try:
            with _send_lock:
                tx_hash = _send(bot_state, action_id)
        except Exception as e:
            _finish_failed(bot_state, bot, action_id, e)
            return
        _finish_paid(bot_state, bot, action_id, tx_hash)
    except Exception as e:
        # The sending is over, this is about saving the result
        log_message(f"Payout bookkeeping failed for {action_id}: {e}\n{traceback.format_exc()}", "error_log", True)
        alert_owner(bot_state, bot, f"⚠️ {action_id}: a payout ran but its result could not be saved: {e}\nCheck the wallet before doing anything: /tradeinfo {action_id}")
    finally:
        _active.discard(action_id)

def _send(bot_state, action_id):
    from imports.wallet_utils import escrow_balance, escrow_transfers_sent # here to avoid a circular import
    details = load(bot_state, action_id)
    payout, currency, address = details['payout'], details['currency'], details['ourAddress']
    log_message(f"Payout ({payout['kind']}) for {action_id} to {payout['to']}", address)

    balance = escrow_balance(address, currency)
    sent = escrow_transfers_sent(address) if currency in BSC else 0
    before = payout['balance_before']
    if sent and not payout['steps']:
        raise PayoutError("Money has already left this wallet in a transfer that is not part of this payout. Check it on the explorer")
    if currency not in BSC and before is not None and balance < Decimal(before):
        raise PayoutError(f"The wallet went from {before} to {balance} since the first attempt, so it was probably paid already. Check it on the explorer")
    needed = Decimal(details['tradeAmount']) if payout['kind'] == 'release' else Decimal(0)
    if not sent and (balance <= 0 or balance < needed):
        raise PayoutError(f"The wallet holds {balance} {currency}" + (f", {needed} is needed" if needed else ""))
    if before is None:
        payout['balance_before'] = str(balance)
        save(bot_state, action_id, details)

    plan = {
        **details,
        'brokerTrade': details.get('brokerTrade', False), # old shop orders have no broker fields
        'broker_fee': details.get('broker_fee', 0),
        'brokerAddress': details.get('brokerAddress', ''),
    }
    if payout['kind'] == 'refund':
        # Everything in the wallet goes back, without escrow or broker fee
        plan.update(fee='0', brokerTrade=False, broker_fee=0, brokerAddress='', tradeAmount=payout.get('amount') or str(balance))
        payout['amount'] = plan['tradeAmount']

    def record(step, tx_hash):
        """Called with the hash of every transfer, for BSC even before it is sent."""
        payout['steps'].setdefault(str(step), []).append(tx_hash)
        save(bot_state, action_id, details)

    try:
        secret_key = bot_state.get_wallet_info(action_id)['secretKey']
    except Exception:
        raise PayoutError("The key of this escrow wallet could not be loaded")

    args = (address, secret_key, payout['to'], plan)
    if currency == 'LTC':
        from imports.ltctransactionsender import send_ltc_transaction
        return send_ltc_transaction(*args, os.getenv('BLOCK_CYPHER_API_TOKEN'), bot_state.config['ltc_fee_wallet'], record)
    if currency == 'DOGE':
        from imports.doge_transaction_sender import send_doge_transaction
        return send_doge_transaction(*args, os.getenv('BLOCK_CYPHER_API_TOKEN'), bot_state.config['doge_fee_wallet'], record)
    if currency == 'SOL (Solana)':
        from imports.simple_sol_to_sol_sender import send_sol_transaction
        return send_sol_transaction(*args, os.getenv('SOLANA_FEE_PAYER_SECRET'), record)
    if currency == 'USDT (Solana)':
        from imports.usdt_sol_sender import send_usdt_sol_transaction
        return send_usdt_sol_transaction(*args, os.getenv('SOLANA_FEE_PAYER_SECRET'), record)
    if currency == 'BNB (BSC Bep-20)':
        from imports.simple_bnb_transaction import send_bnb_transaction
        return send_bnb_transaction(*args, os.getenv('BSC_FEE_PAYER_SECRET'), record, payout['steps'])
    if currency == 'USDT (BSC Bep-20)':
        from imports.usdt_bnb_sender import send_usdt_bnb_transaction
        return send_usdt_bnb_transaction(*args, os.getenv('BSC_FEE_PAYER_SECRET'), record, payout['steps'])
    raise PayoutError(f"Unknown currency: {currency}")

def _finish_paid(bot_state, bot, action_id, tx_hash):
    details = load(bot_state, action_id)
    payout = details['payout']
    payout.update(state='done', updated=int(time.time()), error='')
    details['needs_owner'] = ''
    if payout['kind'] == 'refund':
        details['status'] = 'close[refunded]'
    else:
        details['status'] = 'close[completed]' if is_trade_id(action_id) else 'close[success]'
    save(bot_state, action_id, details)

    link = tx_link(details['currency'], tx_hash)
    log_message(f"Payout ({payout['kind']}) for {action_id} done: {link}", details['ourAddress'])
    seller = seller_of(bot_state, details)
    if payout['kind'] == 'refund':
        tell(bot, details.get('buyer'), f"Your payment for {action_id} has been refunded.\n{link}")
        tell(bot, seller, f"{action_id} was refunded to the buyer.")
    else:
        if payout['by_owner']:
            tell(bot, details.get('buyer'), f"Support has released the payment for {action_id} to the seller.")
        tell(bot, seller, f"Your payment for {action_id} has been sent.\n{link}\n\nLiked our services? consider donating a portion to help us keep running this!")
        if details.get('brokerTrade'):
            tell(bot, details.get('broker'), f"Your share of {action_id} has been sent.\n{link}")

def _finish_failed(bot_state, bot, action_id, error):
    error = hide_secrets(str(error) or type(error).__name__)
    log_message(f"Payout failed for {action_id}: {error}\n{traceback.format_exc()}", "error_log", True)
    details = load(bot_state, action_id)
    payout = details['payout']
    payout.update(state='failed', updated=int(time.time()), error=error[:300])
    details['status'] = FAILED
    save(bot_state, action_id, details)

    refund = payout['kind'] == 'refund'
    if not payout['by_owner']: # no repeat for every attempt of the owner
        tell(bot, seller_of(bot_state, details), f"Your payment for {action_id} is delayed. Support has been notified, you don't need to do anything.")
    retry = f"/refund {action_id} {payout['to']}" if refund else f"/release {action_id}"
    alert_owner(bot_state, bot,
        f"⚠️ {payout['kind'].capitalize()} failed for {action_id}\n\n"
        f"Currency: {details['currency']}\nTo: {payout['to']}\nEscrow wallet: {details['ourAddress']}\n"
        f"Reason: {payout['error']}\n{tx_link(details['currency'], last_hash(payout))}\n\n"
        f"Details: /tradeinfo {action_id}\nTry again (after 2 minutes): {retry}")

def seller_of(bot_state, details):
    if details.get('seller'):
        return details['seller']
    if details.get('item_id'):
        return (bot_state.get_item_details(details['item_id']) or {}).get('seller')
    return None

def tell(bot, chat_id, text, **kwargs):
    """Message from a background thread. Returns if it arrived, and never raises: an unreachable user must not affect a payout."""
    if not chat_id:
        return False
    try:
        call_bot(bot.send_message(chat_id=chat_id, text=text, **kwargs), timeout=30)
        return True
    except Exception as e:
        log_message(f"Couldn't message {chat_id}: {e}", "error_log", True)
        return False

def alert_stuck_money(bot_state, bot, action_id, reason):
    """Tells the owner and keeps it in /stuck until they dealt with it. Only call this from a background thread."""
    flag_for_owner(bot_state, action_id, reason)
    alert_owner(bot_state, bot, f"⚠️ {action_id}: {reason}. The money is still in the escrow wallet.\nDetails: /tradeinfo {action_id}\nTo give it back: /refund {action_id} <buyer's address>")

def flag_for_owner(bot_state, action_id, reason):
    """Lists a trade in /stuck until a payout starts, /closetrade is used or the trade continues by itself."""
    with bot_state.lock(action_id):
        details = load(bot_state, action_id)
        if details:
            details['needs_owner'] = hide_secrets(reason)
            save(bot_state, action_id, details)

def flag_forgotten_orders(bot_state):
    """At startup: orders and trades paid with an older version can have no deadline, so nothing would ever happen.
    Only lists them in /stuck, the owner has to look at them."""
    waiting = {timer['context'] for timer in bot_state.database.fetch_all_data_intervals_timeouts().values()}
    for tx_id in bot_state.database.find_paid_orders() + bot_state.database.find_trades('open[paid]'):
        details = load(bot_state, tx_id)
        if tx_id not in waiting and details and not details.get('needs_owner'):
            flag_for_owner(bot_state, tx_id, "Paid, but without a deadline, probably from before an update. Check with both people")

def alert_owner(bot_state, bot, text):
    tell(bot, bot_state.config.get('bot_owner'), hide_secrets(text))
